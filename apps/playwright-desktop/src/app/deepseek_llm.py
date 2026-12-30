"""DeepSeek adapter for browser-use with output-format repair.

browser-use gives the model a ``AgentOutput`` function whose ``action`` field is an
array of ``{"action_name": {...parameters...}}`` objects.  DeepSeek's OpenAI-style
tool calling sometimes emits the action parameters at the top level instead, for
example ``{"memory": "...", "tab_id": "5298"}``.  browser-use then rejects the
response and eventually terminates the task after its retry budget is exhausted.

This adapter retries those malformed responses with a targeted correction and, for
unambiguous signatures, repairs them locally.  It also turns a plain JSON/plain-text
reply into the required tool result instead of losing a task to the provider's
occasional "Expected tool_calls" failure.
"""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar, get_args, get_origin, overload

import httpx
from openai import (
	APIConnectionError,
	APIError,
	APIStatusError,
	APITimeoutError,
	AsyncOpenAI,
	RateLimitError,
	Timeout,
)
from pydantic import BaseModel, RootModel, ValidationError

from browser_use.llm.deepseek.chat import ChatDeepSeek
from browser_use.llm.deepseek.serializer import DeepSeekMessageSerializer
from browser_use.llm.exceptions import ModelProviderError, ModelRateLimitError
from browser_use.llm.messages import BaseMessage
from browser_use.llm.schema import SchemaOptimizer
from browser_use.llm.views import ChatInvokeCompletion, ChatInvokeUsage

T = TypeVar("T", bound=BaseModel)

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_DSML_TAG_RE = re.compile(r"</?｜[^>]*>")
# The only action missing from an old/new naming mismatch that can be repaired
# without guessing: browser-use 0.13 calls these actions by the shorter names.
_ACTION_ALIASES = {
	"switch_tab": "switch",
	"close_tab": "close",
	"go_to_url": "navigate",
	"extract_structured_data": "extract",
	"hover_element": "hover",
}
# Non-action fields on AgentOutput. Used to separate them from accidentally
# flattened action parameters.
_BASE_OUTPUT_FIELDS = {
	"thinking",
	"evaluation_previous_goal",
	"memory",
	"next_goal",
	"current_plan_item",
	"plan_update",
}


class _AmbiguousAction(ValueError):
	pass


def _parse_json_object(text: str | None) -> Any:
	if not text:
		return None
	raw = _DSML_TAG_RE.sub("", text).strip()
	candidates = [raw]
	candidates.extend(match.strip() for match in _FENCED_JSON_RE.findall(raw))
	for candidate in candidates:
		try:
			return json.loads(candidate)
		except (json.JSONDecodeError, TypeError):
			pass
	decoder = json.JSONDecoder()
	for index, char in enumerate(raw):
		if char != "{":
			continue
		try:
			parsed, _end = decoder.raw_decode(raw[index:])
		except json.JSONDecodeError:
			continue
		return parsed
	return None


def _json_from_message(message: Any) -> Any:
	tool_calls = getattr(message, "tool_calls", None) or []
	if tool_calls:
		raw = getattr(getattr(tool_calls[0], "function", None), "arguments", None)
		if isinstance(raw, (dict, list)):
			return raw
		parsed = _parse_json_object(raw)
		if parsed is not None:
			return parsed
		return raw
	return _parse_json_object(getattr(message, "content", None))


def _message_detail(message: Any) -> str:
	tool_calls = getattr(message, "tool_calls", None) or []
	if tool_calls:
		raw = getattr(getattr(tool_calls[0], "function", None), "arguments", None)
		text = str(raw)
	else:
		text = getattr(message, "content", None) or ""
	text = _DSML_TAG_RE.sub("", text).strip()
	return text if len(text) <= 1_200 else text[:1_200] + "…"


def _action_types(output_format: type[BaseModel]) -> list[type[BaseModel]]:
	field = output_format.model_fields.get("action")
	if field is None:
		return []
	annotation = field.annotation
	origin = get_origin(annotation)
	if origin is list:
		args = get_args(annotation)
		if not args:
			return []
		element = args[0]
	else:
		element = annotation
	if isinstance(element, type) and issubclass(element, RootModel):
		root_annotation = element.model_fields["root"].annotation
		return [
			item
			for item in get_args(root_annotation)
			if isinstance(item, type) and issubclass(item, BaseModel)
		]
	if isinstance(element, type) and issubclass(element, BaseModel):
		return [element]
	return []


def _required_action_params(param_model: type[BaseModel]) -> set[str]:
	return {name for name, field in param_model.model_fields.items() if field.is_required()}


def _match_action_payload(
	payload: dict[str, Any],
	output_format: type[BaseModel],
) -> dict[str, Any] | None:
	"""Return a wrapped action if the flattened payload has one signature.

	We only accept an unambiguous match.  For example ``tab_id`` fits both
	``switch`` and ``close``, so the adapter asks the model to choose instead of
	guessing and possibly closing the user's tab.
	"""
	if not payload:
		return None
	if len(payload) == 1:
		only_key = next(iter(payload))
		# Already wrapped: {"switch": {"tab_id": "..."}}.
		for action_type in _action_types(output_format):
			fields = action_type.model_fields
			if only_key not in fields:
				continue
			param_model = fields[only_key].annotation
			if isinstance(param_model, type) and issubclass(param_model, BaseModel):
				value = payload[only_key]
				if not isinstance(value, dict):
					return None
				allowed = set(param_model.model_fields)
				required = _required_action_params(param_model)
				if set(value) <= allowed and required <= set(value):
					return {only_key: value}
		if only_key in {"command", "code"}:
			required = {"code"}
			if required <= set(payload):
				return {"evaluate": payload}
	matches: list[dict[str, Any]] = []
	for action_type in _action_types(output_format):
		for name, field in action_type.model_fields.items():
			param_model = field.annotation
			if not (isinstance(param_model, type) and issubclass(param_model, BaseModel)):
				continue
			allowed = set(param_model.model_fields)
			required = _required_action_params(param_model)
			if set(payload) <= allowed and required <= set(payload):
				matches.append({name: payload})
	if len(matches) == 1:
		return matches[0]
	# DeepSeek sometimes flattens an action to just its parameters. When the
	# remaining candidates are a known pair/group, prefer the safe, read-only or
	# non-destructive interpretation rather than burning retries:
	#   tab_id          -> switch (never close a user's tab by guessing)
	#   file_name       -> read_file (never write or screenshot by guessing)
	#   index           -> click
	#   query           -> search
	#   text            -> find_text (done normally also carries success)
	if matches:
		candidate_names = {next(iter(match)) for match in matches}
		for group, preferred in (
			({"switch", "close"}, "switch"),
			({"read_file", "screenshot", "save_as_pdf"}, "read_file"),
			({"click", "dropdown_options", "scroll"}, "click"),
			({"search", "extract"}, "search"),
			({"find_text", "done"}, "find_text"),
		):
			# Some actions are removed by browser-use settings (for example
			# screenshot when vision is disabled), so match a subset as long as
			# the preferred action is actually available.
			if candidate_names <= group and preferred in candidate_names:
				return {preferred: payload}
	return None


def _normalize_action_item(
	item: Any,
	output_format: type[BaseModel],
) -> list[dict[str, Any]]:
	if not isinstance(item, dict) or not item:
		raise ValueError(f"An AgentOutput action must be an object, got {item!r}")
	if "action" in item and isinstance(item["action"], (dict, list)):
		# Accidental extra nesting from the model.
		nested = item["action"]
		nested_items = nested if isinstance(nested, list) else [nested]
		result: list[dict[str, Any]] = []
		for nested_item in nested_items:
			result.extend(_normalize_action_item(nested_item, output_format))
		return result
	# Unwrap {"type": "switch", "params": {...}} shape occasionally produced by
	# OpenAI-compatible providers.
	if set(item) == {"type", "params"} and isinstance(item.get("type"), str):
		name = _ACTION_ALIASES.get(item["type"], item["type"])
		if isinstance(item.get("params"), dict):
			return [{name: item["params"]}]
	# Apply aliases to otherwise valid wrappers.
	aliased = {
		(_ACTION_ALIASES.get(key, key) if key in _ACTION_ALIASES else key): value
		for key, value in item.items()
	}
	valid_names = {
		name
		for action_type in _action_types(output_format)
		for name in action_type.model_fields
	}
	if len(aliased) == 1:
		name, value = next(iter(aliased.items()))
		if name in valid_names and isinstance(value, dict):
			param_model = None
			for action_type in _action_types(output_format):
				if name in action_type.model_fields:
					param_model = action_type.model_fields[name].annotation
					break
			if isinstance(param_model, type) and issubclass(param_model, BaseModel):
				allowed = set(param_model.model_fields)
				required = _required_action_params(param_model)
				if set(value) <= allowed and required <= set(value):
					return [{name: value}]
	# Flattened action object: infer only when the signature is unique.
	matched = _match_action_payload(item, output_format)
	if matched is not None:
		return [matched]
	raise _AmbiguousAction(
		"The action object has an ambiguous action-name/parameter shape: " + repr(item)
	)


def repair_agent_output(
	payload: Any,
	output_format: type[BaseModel],
) -> Any:
	"""Make a provider reply fit browser-use's AgentOutput wrapper.

	Raises ValueError when the action cannot be wrapped without guessing.
	"""
	if isinstance(payload, output_format):
		return payload
	if not isinstance(payload, dict):
		raise ValueError(f"AgentOutput arguments must be an object, got {type(payload).__name__}")
	data = dict(payload)
	fields = output_format.model_fields
	action_value = data.get("action")

	if action_value is None:
		flattened = {key: value for key, value in data.items() if key not in _BASE_OUTPUT_FIELDS}
		if not flattened:
			raise ValueError("AgentOutput has no action field and no action parameters")
		wrapped = _match_action_payload(flattened, output_format)
		if wrapped is None:
			raise _AmbiguousAction(
				"The action parameters were placed at the top level of AgentOutput instead of "
				"inside an action array: " + repr(flattened)
			)
		action_value = [wrapped]
		# Remove accidentally flattened parameters from the base fields.
		data = {key: value for key, value in data.items() if key in _BASE_OUTPUT_FIELDS}
	elif isinstance(action_value, dict):
		action_value = [action_value]
	elif not isinstance(action_value, list):
		raise ValueError("AgentOutput.action must be an array")

	actions: list[dict[str, Any]] = []
	for item in action_value:
		actions.extend(_normalize_action_item(item, output_format))
	if not actions:
		raise ValueError("AgentOutput.action must contain at least one action")
	data["action"] = actions

	# flash mode still requires memory. Filling only required base fields keeps a
	# valid action from being discarded just because the model omitted a label.
	for name, field in fields.items():
		if name in data or name == "action" or not field.is_required():
			continue
		if name in {"thinking", "evaluation_previous_goal", "memory", "next_goal"}:
			data[name] = ""
		elif name == "current_plan_item":
			data[name] = 0
		elif name == "plan_update":
			data[name] = []
		else:
			data[name] = None
	try:
		return output_format.model_validate(data)
	except ValidationError as exc:
		raise ValueError(str(exc)) from exc


def _invoke_usage(response: Any) -> ChatInvokeUsage | None:
	usage = getattr(response, "usage", None)
	if usage is None:
		return None
	prompt_details = getattr(usage, "prompt_tokens_details", None)
	cached = getattr(prompt_details, "cached_tokens", None) if prompt_details is not None else None
	return ChatInvokeUsage(
		prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
		prompt_cached_tokens=int(cached) if cached is not None else None,
		prompt_cache_creation_tokens=None,
		prompt_image_tokens=None,
		completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
		total_tokens=int(getattr(usage, "total_tokens", 0) or 0),
	)


def _correction_message(detail: str) -> str:
	if detail:
		return (
			"Your previous AgentOutput response was rejected: " + detail + "\n\n"
			"Call the AgentOutput function exactly once. Its arguments MUST be an object with "
			"a top-level `action` array. Every action array item must be an object with one key, "
			"the action name, and the action's parameters as that key's value. For example: "
			'{"memory":"switch to the second tab","action":[{"switch":{"tab_id":"5298"}}]}. '
			"Do not place parameters such as tab_id, index, query, url, or text at the top level. "
			"Choose the correct action name from the function schema and retry now."
		)
	return (
		"Your previous reply did not contain the required AgentOutput tool call. Call the "
		"AgentOutput function exactly once with a top-level `action` array. Each action item "
		'must be `{"action_name":{...parameters...}}`. Do not answer with plain text.'
	)


class RepairingChatDeepSeek(ChatDeepSeek):
	"""ChatDeepSeek with graceful handling of common tool-call formatting errors."""

	async def ainvoke(
		self,
		messages: list[BaseMessage],
		output_format: type[T] | None = None,
		tools: list[dict[str, Any]] | None = None,
		stop: list[str] | None = None,
		**kwargs: Any,
	) -> ChatInvokeCompletion[T] | ChatInvokeCompletion[str]:
		# This adapter exists for browser-use's structured AgentOutput calls. Keep
		# all other paths exactly as browser-use implements them.
		if output_format is None or not hasattr(output_format, "model_json_schema"):
			return await super().ainvoke(
				messages,
				output_format=output_format,
				tools=tools,
				stop=stop,
				**kwargs,
			)

		client: AsyncOpenAI = self._client()
		ds_messages = DeepSeekMessageSerializer.serialize_messages(messages)
		common = self._request_kwargs()
		tool_name = output_format.__name__
		schema = SchemaOptimizer.create_optimized_json_schema(output_format)
		schema.pop("title", None)
		call_tools = [
			{
				"type": "function",
				"function": {
					"name": tool_name,
					"description": f"Return a JSON object of type {tool_name}",
					"parameters": schema,
				},
			}
		]
		tool_choice = {"type": "function", "function": {"name": tool_name}}

		last_detail = ""
		for attempt_index in range(3):
			request_messages = list(ds_messages)
			if attempt_index:
				request_messages.append({"role": "user", "content": _correction_message(last_detail)})
			try:
				response = await client.chat.completions.create(
					model=self.model,
					messages=request_messages,  # type: ignore[arg-type]
					tools=call_tools,  # type: ignore[arg-type]
					tool_choice=tool_choice,  # type: ignore[arg-type]
					**common,
				)
				message = response.choices[0].message
				last_detail = _message_detail(message)
				payload = _json_from_message(message)
				repaired = repair_agent_output(payload, output_format)
				return ChatInvokeCompletion(completion=repaired, usage=_invoke_usage(response))
			except RateLimitError as exc:
				raise ModelRateLimitError(str(exc), model=self.name) from exc
			except (APIError, APIConnectionError, APITimeoutError, APIStatusError) as exc:
				raise ModelProviderError(str(exc), model=self.name) from exc
			except (ModelProviderError, ModelRateLimitError):
				raise
			except (ValueError, ValidationError):
				# Malformed provider output: retry with a correction. After the
				# third attempt, surface the last payload so the caller's own
				# retry/logging can see the real cause.
				if attempt_index < 2:
					continue
				raise ModelProviderError(
					"DeepSeek repeatedly returned an invalid AgentOutput. Last response: "
					+ (last_detail or "<empty>"),
					model=self.name,
				)
			except Exception as exc:
				raise ModelProviderError(str(exc), model=self.name) from exc
		raise ModelProviderError("DeepSeek returned no usable AgentOutput", model=self.name)
