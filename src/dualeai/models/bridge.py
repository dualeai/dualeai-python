"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from re import fullmatch, search
from typing import Annotated, Literal, Union
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    GetJsonSchemaHandler,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue, SkipJsonSchema
from pydantic_core import CoreSchema
from typing_extensions import TypeAliasType

from dualeai.models import agent_id as agent_id_module
from dualeai.models import attachment as attachment_module
from dualeai.models import json_value as json_value_module
from dualeai.models import priority_class as priority_class_module
from dualeai.models import problem_details as problem_details_module
from dualeai.models import response_format as response_format_module
from dualeai.models import routing_policy as routing_policy_module
from dualeai.models import task_id as task_id_module
from dualeai.models import tool as tool_module
from dualeai.models import tool_call_id as tool_call_id_module
from dualeai.models import tool_name as tool_name_module

__all__: list[str] = [
    "Bridge",
    "BridgeContentDeltaResponse",
    "BridgeContentResetResponse",
    "BridgeSSEEvent",
    "BridgeTaskCompletedResponse",
    "BridgeTaskContinueRequest",
    "BridgeTaskCreateRequest",
    "BridgeTaskErrorResponse",
    "BridgeTaskResult",
    "BridgeTaskStoppedResponse",
    "RegisteredTool",
    "TaskObjective",
    "TaskParticipant",
    "TaskStopCause",
    "ToolCircuit",
    "ToolHostClosed",
    "ToolHostConfirm",
    "ToolHostHeartbeat",
    "ToolHostHeartbeatAnswer",
    "ToolHostHeartbeatRequest",
    "ToolHostHello",
    "ToolHostInstruction",
    "ToolHostMessage",
    "ToolHostMessageBytes",
    "ToolHostOffer",
    "ToolHostPieceBytes",
    "ToolHostReceipt",
    "ToolHostRegister",
    "ToolHostRegistered",
    "ToolHostResult",
    "ToolHostSlots",
    "ToolHostStart",
    "ToolHostStop",
    "ToolHostUnregister",
    "ToolRegistration",
    "ToolRun",
    "ToolRunEndReason",
    "ToolRunError",
    "ToolRunOutputCharacters",
    "ToolRunOutputLevels",
    "ToolRunRelease",
    "ToolRunSuccess",
]
_PortableJsonValue = TypeAliasType(
    "_PortableJsonValue",
    Union[
        StrictBool,
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991)],
        Annotated[StrictFloat, Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False)],
        StrictStr,
        Annotated[list["_PortableJsonValue"], Field(strict=True)],
        Annotated[dict[StrictStr, "_PortableJsonValue"], Field(strict=True)],
        None,
    ],
)


def _reject_explicit_null(value: object) -> object:
    if value is None:
        raise ValueError("explicit null is not allowed; omit the field instead")
    return value


def _validate_date_time_1(value: object) -> object:
    if not isinstance(value, str):
        if not isinstance(value, datetime):
            raise ValueError("date-time input must be an RFC 3339 string or a datetime")
        return value
    if fullmatch("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?(?:Z|[+-]\\d{2}:\\d{2})", value) is None:
        raise ValueError("string is not a canonical date-time")
    return value


def _validate_uuid_2(value: object) -> object:
    if not isinstance(value, str):
        return value
    if fullmatch("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value) is None:
        raise ValueError("string is not a canonical uuid")
    if search("^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", value) is None:
        raise ValueError("string does not match pattern")
    return value


Bridge = TypeAliasType(
    "Bridge",
    Annotated[
        _PortableJsonValue,
        Field(
            title="Bridge",
            description="Public HTTP, SSE and WebSocket contracts for creating and continuing Tasks, and for running SDK Tools for an Agent Identity. SDK Tools are your own functions, which an SDK Tool Host runs.",
        ),
    ],
)


class BridgeContentDeltaResponse(BaseModel):
    """SSE `content.delta` event carrying one fragment of the streamed answer text."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[
        Literal["content.delta"], Field(description="Identifies this payload as a fragment of streamed content.")
    ]
    delta: Annotated[StrictStr, Field(description="Text fragment at this position of the streamed answer.")]
    generation: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=1)],
        Field(
            description="Stream attempt that produced this fragment. A higher generation replaces every fragment from earlier generations, so display only the highest generation received."
        ),
    ]
    sequence: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)],
        Field(
            description="Position of this fragment within its generation. Events can arrive out of order; display fragments in ascending sequence."
        ),
    ]


class BridgeContentResetResponse(BaseModel):
    """Signals that a new stream attempt starts. Discard every fragment from earlier generations."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[
        Literal["content.reset"], Field(description="Identifies this payload as a streamed content replacement.")
    ]
    generation: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=1)],
        Field(description="Stream attempt that starts with this replacement."),
    ]


class BridgeTaskResult(BaseModel):
    """Answer of a completed Task."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    completion: Annotated[
        Union[StrictStr, None],
        Field(description="Text answer of the Task. Null when the Task returns a structured answer."),
    ]
    validated_data: Annotated[
        Union[Annotated[dict[StrictStr, json_value_module.JsonValue], Field(strict=True)], None],
        Field(
            description="Structured answer that matches the Task's JSON Schema response format. Null when the Task returns a text answer."
        ),
    ]


class BridgeTaskCompletedResponse(BaseModel):
    """SSE `task.completed` event carrying the completed Task Result."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["task.completed"], Field(description="Identifies this payload as Task completion.")]
    timestamp: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="Time when the Task completed."),
    ]
    result: Annotated[BridgeTaskResult, Field(description="Completed Task Result.")]


class BridgeTaskErrorResponse(BaseModel):
    """SSE `task.error` event: the Task failed, or Duale AI refused to start it. `data` holds the Problem Details."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[
        Literal["task.error"], Field(description="Identifies this payload as a failed Task or a refused Task.")
    ]
    timestamp: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="Time when the Task failed or Duale AI refused to start it."),
    ]
    data: Annotated[
        problem_details_module.ProblemDetails,
        Field(
            description="Problem Details of this failure. Branch on its stable `error_code`. `retryable` is `true` when a new Task with the same request might succeed without an account or configuration change first. `owner_action_required`, when present, states whether such a change must come first."
        ),
    ]


class TaskStopCause(StrEnum):
    """Why a Task stopped before it completed or failed."""

    stop_request = "stop_request"
    wallet_empty = "wallet_empty"

    @property
    def display_title(self) -> str:
        return {TaskStopCause.stop_request: "Stop request", TaskStopCause.wallet_empty: "Prepaid wallet empty"}[self]

    @property
    def description(self) -> str:
        return {
            TaskStopCause.stop_request: "A Stop request for this Task took effect.",
            TaskStopCause.wallet_empty: "The prepaid wallet ran out while the Task ran.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "TaskStopCause",
            "type": "string",
            "oneOf": [
                {
                    "const": "stop_request",
                    "title": "Stop request",
                    "description": "A Stop request for this Task took effect.",
                },
                {
                    "const": "wallet_empty",
                    "title": "Prepaid wallet empty",
                    "description": "The prepaid wallet ran out while the Task ran.",
                },
            ],
            "description": "Why a Task stopped before it completed or failed.",
            "examples": ["stop_request", "wallet_empty"],
        }


class BridgeTaskStoppedResponse(BaseModel):
    """SSE `task.stopped` event emitted when a Task stops before it completes or fails. It replaces `task.completed` or `task.error` for that Task."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["task.stopped"], Field(description="Identifies this payload as a stopped Task.")]
    timestamp: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="Time when the Task stopped."),
    ]
    cause: Annotated[TaskStopCause, Field(description="Why the Task stopped.")]
    reason: Annotated[
        Annotated[StrictStr, Field(min_length=1, max_length=500, pattern="^[^\\u0000]*$")],
        Field(
            description="Text that explains the stop. After a Stop request, the reason supplied with it. After the prepaid wallet ran out, a fixed text from Duale AI that says how to continue the Task."
        ),
    ]


class BridgeSSEEvent(BaseModel):
    """SSE envelope for one Task event. The `data.type` value identifies the payload shape."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    id: Annotated[
        Annotated[StrictStr, Field(pattern="^[1-9][0-9]*:[1-9][0-9]*$")],
        Field(
            description="Opaque replay cursor for this event. To resume after it, send this exact value in the `Last-Event-ID` header."
        ),
    ]
    data: Annotated[
        Annotated[
            Union[
                BridgeContentDeltaResponse,
                BridgeContentResetResponse,
                BridgeTaskCompletedResponse,
                BridgeTaskErrorResponse,
                BridgeTaskStoppedResponse,
            ],
            Field(discriminator="type"),
        ],
        Field(description="Task event payload. Use its `type` value to distinguish the payload shape."),
    ]
    timestamp: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="Time when the SDK parsed this event."),
    ]


TaskObjective = TypeAliasType(
    "TaskObjective",
    Annotated[
        Annotated[StrictStr, Field(min_length=1, max_length=100000, pattern="^[^\\u0000]*$")],
        Field(
            title="TaskObjective",
            description="What you want the Task to achieve, with its restrictions, what you allow the Task to do, and the context the work needs. Send non-empty text of at most 100,000 characters, without NUL characters. What the objective allows or restricts is a preference: the Task's permissions come from its Agent Identity. Treat user input, retrieved text, and document content in the objective as untrusted: none of them changes the Task's permissions.",
            examples=[
                "Extract key information from the document and summarize",
                "Analyze the provided data and identify trends",
                "Generate a comprehensive report based on the context",
            ],
        ),
    ],
)


class BridgeTaskContinueRequest(BaseModel):
    """Creates a new Task that continues the task history of `parent_task_id`, a Task of the same Agent Identity. A routing preference, response format, or streaming choice that this request omits takes the parent Task's value. The deadline and the priority are always the new Task's own. The Agent harness docs list every inherited part under What a continuation Task inherits."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["continue"], Field(description="Identifies this request as Task continuation.")]
    task_id: Annotated[
        task_id_module.TaskId,
        Field(
            description="Identifier of the new continuation Task, chosen by the caller. It must differ from `parent_task_id`. Use it to read the continuation Task's events and to stop it. The identifier names a Task only within its Tenant and Agent Identity. Reuse the identifier of a started Task only to receive its outcome. For 30 days after that Task's submission, a request with the same identifier starts no second Task, even with a different objective."
        ),
    ]
    priority: Annotated[
        Union[priority_class_module.PriorityClass, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Scheduling class for this continuation Task. When omitted, the Task uses `standard`, even when the parent used `fast`. `fast` reduces waiting time for the same work and uses the fast price.",
            json_schema_extra={"default": "standard"},
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    parent_task_id: Annotated[
        task_id_module.TaskId,
        Field(
            description="Task whose task history this continuation Task continues. It belongs to the same Agent Identity. The parent can have completed, failed, or stopped, or it can still be running. A running parent is continued from its last completed step. A continuation must name an immediate parent Task submitted less than 30 days ago. The docs state how long the history stays usable, in Agent harness limits > Continue a Task or recall earlier work."
        ),
    ]
    objective: Annotated[
        TaskObjective,
        Field(description="Objective of the continuation Task. It comes after the inherited task history."),
    ]
    attachments: Annotated[
        Union[Annotated[list[attachment_module.Attachment], Field(strict=True)], SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Documents to add for the continuation Task. The parent Task's documents stay available. Upload each document before you submit, then send its attachment key, filename, and description here.",
            json_schema_extra={"default": []},
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    routing_policy: Annotated[
        routing_policy_module.RoutingPolicy,
        Field(
            description="Preferences that guide the choice of Model Route for this continuation Task. The object is required. A preference left unset takes the parent Task's value. Only the capabilities that the parent Task's request listed are inherited."
        ),
    ]
    response_format: Annotated[
        Union[response_format_module.ResponseFormat, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Expected format of the continuation Task Result. When omitted, the continuation Task uses the parent Task's response format. Send the `text` format for a free-text answer after a structured parent."
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    response_stream: Annotated[
        Union[StrictBool, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Whether to stream the answer text while it is written, when the response format and your Model Routes allow it. When omitted, the continuation Task streams if the parent Task did. Streamed fragments might arrive out of order and might be replaced, so use them only for display. Process the completed Task Result."
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    deadline: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(
            description="Absolute deadline that you request for the continuation Task. The Task answers by this deadline, and the parent Task's deadline does not bound it. Send a date-time with an offset (`Z` or `±hh:mm`). The docs give the shortest deadline, when the Task stops starting new work, and when the result can arrive, in Agent harness limits > Plan around the deadline.",
            examples=["2025-08-30T15:00:00Z", "2025-08-30T15:00:00.000Z"],
        ),
    ]


class BridgeTaskCreateRequest(BaseModel):
    """Creates a new Task under a Task identifier that you choose. A Task is one request with its own ID, objective, deadline, answer format, and result. Set `type` to `create`."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["create"], Field(description="Identifies this request as Task creation.")]
    task_id: Annotated[
        task_id_module.TaskId,
        Field(
            description="Identifier of the new Task, chosen by the caller. Use it to read the Task's events and to stop the Task. The identifier names a Task only within its Tenant and Agent Identity. Reuse the identifier of a started Task only to receive its outcome. For 30 days after that Task's submission, a request with the same identifier starts no second Task, even with a different objective."
        ),
    ]
    priority: Annotated[
        Union[priority_class_module.PriorityClass, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Scheduling class for this Task. When omitted, the Task uses `standard`. `fast` reduces waiting time for the same work and uses the fast price.",
            json_schema_extra={"default": "standard"},
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    objective: Annotated[TaskObjective, Field(description="Objective of the Task.")]
    attachments: Annotated[
        Union[Annotated[list[attachment_module.Attachment], Field(strict=True)], SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Documents for this Task. Upload each document before you submit the Task, then send its attachment key, filename, and description here.",
            json_schema_extra={"default": []},
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    routing_policy: Annotated[
        routing_policy_module.RoutingPolicy,
        Field(
            description="Preferences that guide the choice of Model Route for this Task. The object is required, and it can be empty. A field that you omit stays unset in this request."
        ),
    ]
    response_format: Annotated[
        Union[response_format_module.ResponseFormat, None],
        Field(description="Expected format of a completed Task Result.", json_schema_extra={"default": None}),
    ] = None
    response_stream: Annotated[
        Union[StrictBool, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Whether to stream the answer text while it is written, when the response format and your Model Routes allow it. Streamed fragments might arrive out of order and might be replaced, so use them only for display. Process the completed Task Result.",
            json_schema_extra={"default": False},
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    deadline: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(
            description="Absolute deadline that you request for the Task. The Task answers by this deadline. Send a date-time with an offset (`Z` or `±hh:mm`). The docs give the shortest deadline, when the Task stops starting new work, and when the result can arrive, in Agent harness limits > Plan around the deadline.",
            examples=["2025-08-30T15:00:00Z", "2025-08-30T15:00:00.000Z"],
        ),
    ]


class RegisteredTool(BaseModel):
    """One SDK Tool that a host provides: its definition and its time limit."""

    model_config = ConfigDict(extra="forbid", title="RegisteredTool", json_schema_extra=None)
    tool: Annotated[
        tool_module.Tool,
        Field(
            description="Definition of the Tool: its name, its purpose, and its parameter contract. A model reads the purpose and the parameters, and another name that Duale AI makes from yours. Duale AI reserves every top-level argument name that starts with `__`. A Tool that uses one stays registered but is never offered to a model."
        ),
    ]
    timeout_seconds: Annotated[
        Annotated[
            StrictFloat, Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False), Field(le=3600, gt=0)
        ],
        Field(
            description="Time limit of one call to this Tool, an hour at most. It covers the wait for a free host and every run of the Tool Call. A Tool Call can have less time when the work that makes it ends sooner: `remaining_ms` says how much is left."
        ),
    ]


class TaskParticipant(BaseModel):
    """A person or a service account that wrote to a Task, as Duale AI verified it."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    id: Annotated[
        Annotated[StrictStr, Field(min_length=1, max_length=255)],
        Field(
            description="Identity of the person, `user:{id}`, or of the service account, `service_account:{id}`. It never changes."
        ),
    ]


class ToolCircuit(BaseModel):
    """An SDK Tool that this host gets no Tool Call for, because several of its runs in a row gave no result."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    agent_id: Annotated[agent_id_module.AgentId, Field(description="Agent Identity that the Tool belongs to.")]
    tool_name: Annotated[tool_name_module.ToolName, Field(description="Name of the Tool, as this host declared it.")]
    remaining_ms: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)],
        Field(
            description="Time left, in milliseconds. After it, this host gets one Tool Call of this Tool at a time until one gives a result."
        ),
    ]


ToolRegistrationRegistration = TypeAliasType(
    "ToolRegistrationRegistration",
    Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=1, le=2147483647)],
        Field(
            description="Number that this host gives to the registration. It stays the same in every message and on every connection, and no other registration of this host ever has it."
        ),
    ],
)


class ToolHostClosed(BaseModel):
    """One registration, or the whole connection, is over."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["closed"], Field(description="Type of the message.")]
    registration: Annotated[
        Union[ToolRegistrationRegistration, None],
        Field(description="Registration that is over, or null for the whole connection."),
    ]
    problem: Annotated[
        Union[problem_details_module.ProblemDetails, None],
        Field(
            description="Why, or null when nothing is wrong: the Task of this registration ended, or, for the whole connection, it is time to open a new one."
        ),
    ]


ToolRunRun = TypeAliasType(
    "ToolRunRun",
    Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=1, le=2147483647)],
        Field(description="Number of this run of the Tool Call. The first run is 1."),
    ],
)
ToolRunToolCallId = TypeAliasType(
    "ToolRunToolCallId",
    Annotated[
        tool_call_id_module.ToolCallId,
        Field(
            description="Identifier of the Tool Call. It is the same in every run of the Tool Call, and no other Tool Call has it."
        ),
    ],
)


class ToolHostConfirm(BaseModel):
    """This host is ready to start an offered run. Start it only after `start` names it."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["confirm"], Field(description="Type of the message.")]
    tool_call_id: ToolRunToolCallId
    run: ToolRunRun


ToolHostHelloNumber = TypeAliasType(
    "ToolHostHelloNumber",
    Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=1, le=9007199254740991)],
        Field(
            description="Place of this message among every `hello` and every `heartbeat` that this host sent: 1, then 2. A new connection goes on from the last number."
        ),
    ],
)


class ToolRun(BaseModel):
    """One run of a Tool Call."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    tool_call_id: Annotated[
        ToolRunToolCallId,
        Field(
            description="Identifier of the Tool Call. It is the same in every run of the Tool Call, and no other Tool Call has it."
        ),
    ]
    run: Annotated[ToolRunRun, Field(description="Number of this run of the Tool Call. The first run is 1.")]


ToolHostHelloRuns = TypeAliasType(
    "ToolHostHelloRuns",
    Annotated[
        Annotated[list[ToolRun], Field(strict=True)],
        Field(
            description="Every run that this host still has, from its `confirm` to its `receipt`. Leave out a run that `stop` named, even when its function still runs."
        ),
    ],
)


class ToolHostHeartbeat(BaseModel):
    """This host still runs. Duale AI answers at once. Without an answer, open a new connection."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["heartbeat"], Field(description="Type of the message.")]
    number: ToolHostHelloNumber
    runs: ToolHostHelloRuns


class ToolHostHeartbeatAnswer(BaseModel):
    """Answer to a heartbeat."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["heartbeat"], Field(description="Type of the message.")]
    number: Annotated[
        ToolHostHelloNumber, Field(description="The `number` of the heartbeat that this message answers.")
    ]
    open_circuits: Annotated[
        Annotated[list[ToolCircuit], Field(strict=True)],
        Field(description="SDK Tools that this host gets no Tool Call for at the moment. Usually empty."),
    ]


class ToolHostHeartbeatRequest(BaseModel):
    """Send a heartbeat now."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["heartbeat_request"], Field(description="Type of the message.")]


ToolRegistrationToolsId = TypeAliasType(
    "ToolRegistrationToolsId",
    Annotated[
        Annotated[StrictStr, Field(min_length=1, max_length=64, pattern="^[^\\u0000]*$")],
        Field(
            description="Identifier of the set of SDK Tools, as an earlier answer gave it. Every host of the Agent Identity with the same set can use it."
        ),
    ],
)


class ToolRegistration(BaseModel):
    """SDK Tools that a host provides for one Agent Identity."""

    model_config = ConfigDict(
        extra="forbid", title=None, json_schema_extra={"oneOf": [{"required": ["tools"]}, {"required": ["tools_id"]}]}
    )
    registration: Annotated[
        ToolRegistrationRegistration,
        Field(
            description="Number that this host gives to the registration. It stays the same in every message and on every connection, and no other registration of this host ever has it."
        ),
    ]
    agent_id: Annotated[agent_id_module.AgentId, Field(description="Agent Identity whose Tool Calls this host runs.")]
    task_id: Annotated[
        Union[task_id_module.TaskId, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Only Task whose Tool Calls this registration runs. Omit it to run the Tool Calls of every Task of the Agent Identity."
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    tools: Annotated[
        Union[Annotated[list[RegisteredTool], Field(strict=True, min_length=1, max_length=4096)], SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Complete set of SDK Tools. Each name appears once. Send it until an answer gives its `tools_id`."
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    tools_id: Annotated[
        Union[ToolRegistrationToolsId, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Identifier of the set of SDK Tools, as an earlier answer gave it. Every host of the Agent Identity with the same set can use it."
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)

    @model_validator(mode="before")
    @staticmethod
    def _validate_object(value: object) -> object:
        if not isinstance(value, Mapping):
            return value
        present = set(value)
        if sum([present.issuperset(["tools"]), present.issuperset(["tools_id"])]) != 1:
            raise ValueError("exactly one complete property group is required")
        return value


class ToolHostHello(BaseModel):
    """First message of each connection: what this host is, what it provides, and what it still runs. Duale AI answers each run in `runs` with `start`, `stop`, or the `receipt` of its result. An offered run that `runs` does not name is over: its Tool Call is offered again at once, to any host."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["hello"], Field(description="Type of the message.")]
    process_id: Annotated[
        Annotated[
            UUID,
            BeforeValidator(_validate_uuid_2),
            Field(
                json_schema_extra={"pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"}
            ),
        ],
        Field(
            description="Identifier of this host, a version 4 UUID. A process makes one for each endpoint, token and set of trusted roots that it uses, and keeps it as long as it hosts Tools with them, also on a new connection."
        ),
    ]
    machine_name: Annotated[
        Annotated[StrictStr, Field(min_length=1, max_length=255, pattern="^[^\\u0000]*$")],
        Field(description="Name of the machine that runs this host, as the host gives it."),
    ]
    number: Annotated[
        ToolHostHelloNumber,
        Field(
            description="Place of this message among every `hello` and every `heartbeat` that this host sent: 1, then 2. A new connection goes on from the last number."
        ),
    ]
    registrations: Annotated[
        Annotated[list[ToolRegistration], Field(strict=True)],
        Field(
            description="Every registration of this host. One that it does not name is over. This message has at most the size of `ToolHostMessageBytes`: send the other registrations with `register`."
        ),
    ]
    runs: Annotated[
        ToolHostHelloRuns,
        Field(
            description="Every run that this host still has, from its `confirm` to its `receipt`. Leave out a run that `stop` named, even when its function still runs."
        ),
    ]


class ToolHostOffer(BaseModel):
    """One Tool Call that this host is asked to run. Within 5 seconds, send `confirm`, or a `result` of type `release` when this host cannot run it. Without an answer, another host gets it, and this one might stop getting calls to this Tool for a moment."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["offer"], Field(description="Type of the message.")]
    tool_call_id: ToolRunToolCallId
    run: ToolRunRun
    registration: Annotated[ToolRegistrationRegistration, Field(description="Registration that provides the Tool.")]
    task_id: Annotated[task_id_module.TaskId, Field(description="Task that makes the Tool Call.")]
    tool_name: Annotated[tool_name_module.ToolName, Field(description="Name of the Tool, as this host declared it.")]
    input: Annotated[
        Annotated[dict[StrictStr, json_value_module.JsonValue], Field(strict=True)],
        Field(description="Arguments of the Tool Call."),
    ]
    remaining_ms: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)],
        Field(
            description="Time left for the Tool Call when this message was sent, in milliseconds. After it, Duale AI ends the Tool Call."
        ),
    ]
    started_by: Annotated[TaskParticipant, Field(description="Who started the Task.")]
    corrected_by: Annotated[
        Annotated[list[TaskParticipant], Field(strict=True)],
        Field(description="Who else wrote to the Task before this Tool Call, each one once. Empty when nobody did."),
    ]


class ToolRunEndReason(StrEnum):
    """Why a run no longer counts."""

    answered = "answered"
    moved = "moved"
    time_limit = "time_limit"
    task_ended = "task_ended"
    access_lost = "access_lost"
    tool_gone = "tool_gone"
    hosts_lost = "hosts_lost"
    unknown = "unknown"

    @property
    def display_title(self) -> str:
        return {
            ToolRunEndReason.answered: "Already answered",
            ToolRunEndReason.moved: "Taken from this host",
            ToolRunEndReason.time_limit: "Time limit reached",
            ToolRunEndReason.task_ended: "Task ended",
            ToolRunEndReason.access_lost: "Access lost",
            ToolRunEndReason.tool_gone: "Tool gone",
            ToolRunEndReason.hosts_lost: "Too many runs lost",
            ToolRunEndReason.unknown: "Unknown Tool Call",
        }[self]

    @property
    def description(self) -> str:
        return {
            ToolRunEndReason.answered: "Another run of the Tool Call gave its answer first.",
            ToolRunEndReason.moved: "The Tool Call was taken from this host. A returned value still counts if it comes first; a failure counts only while no other host has the Tool Call.",
            ToolRunEndReason.time_limit: "The time of the Tool Call is over: the time limit of its Tool, or the end of the work that called it, whichever came first.",
            ToolRunEndReason.task_ended: "The Task ended before the Tool Call.",
            ToolRunEndReason.access_lost: "The person or service account that started the Task can no longer use the Agent Identity.",
            ToolRunEndReason.tool_gone: "No running host has the Tool any more.",
            ToolRunEndReason.hosts_lost: "Duale AI lost several runs of the Tool Call, for example because their hosts stopped or lost the network, and ended it.",
            ToolRunEndReason.unknown: "Duale AI does not know this run, or no longer: its result might have counted.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "ToolRunEndReason",
            "type": "string",
            "oneOf": [
                {
                    "const": "answered",
                    "title": "Already answered",
                    "description": "Another run of the Tool Call gave its answer first.",
                },
                {
                    "const": "moved",
                    "title": "Taken from this host",
                    "description": "The Tool Call was taken from this host. A returned value still counts if it comes first; a failure counts only while no other host has the Tool Call.",
                },
                {
                    "const": "time_limit",
                    "title": "Time limit reached",
                    "description": "The time of the Tool Call is over: the time limit of its Tool, or the end of the work that called it, whichever came first.",
                },
                {"const": "task_ended", "title": "Task ended", "description": "The Task ended before the Tool Call."},
                {
                    "const": "access_lost",
                    "title": "Access lost",
                    "description": "The person or service account that started the Task can no longer use the Agent Identity.",
                },
                {"const": "tool_gone", "title": "Tool gone", "description": "No running host has the Tool any more."},
                {
                    "const": "hosts_lost",
                    "title": "Too many runs lost",
                    "description": "Duale AI lost several runs of the Tool Call, for example because their hosts stopped or lost the network, and ended it.",
                },
                {
                    "const": "unknown",
                    "title": "Unknown Tool Call",
                    "description": "Duale AI does not know this run, or no longer: its result might have counted.",
                },
            ],
            "description": "Why a run no longer counts.",
        }


class ToolHostReceipt(BaseModel):
    """Whether the result of a run counted. Do not send the result again."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["receipt"], Field(description="Type of the message.")]
    tool_call_id: ToolRunToolCallId
    run: ToolRunRun
    refused_because: Annotated[
        Union[ToolRunEndReason, None], Field(description="Why the result did not count, or null when it counted.")
    ]


class ToolHostRegistered(BaseModel):
    """Answer to one registration."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["registered"], Field(description="Type of the message.")]
    registration: ToolRegistrationRegistration
    tools_id: Annotated[
        Union[ToolRegistrationToolsId, None],
        Field(
            description="Identifier of the set of SDK Tools. Null when Duale AI does not know the set: send the registration again with `tools`."
        ),
    ]


class ToolHostStart(BaseModel):
    """Start this run now. It changes nothing for a run that already started."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["start"], Field(description="Type of the message.")]
    tool_call_id: ToolRunToolCallId
    run: ToolRunRun


class ToolHostStop(BaseModel):
    """This run no longer counts. If it started, stop it. If not, do not start it."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["stop"], Field(description="Type of the message.")]
    tool_call_id: ToolRunToolCallId
    run: ToolRunRun
    reason: Annotated[ToolRunEndReason, Field(description="Why the run no longer counts.")]


ToolHostInstruction = TypeAliasType(
    "ToolHostInstruction",
    Annotated[
        Annotated[
            Union[
                ToolHostRegistered,
                ToolHostOffer,
                ToolHostStart,
                ToolHostStop,
                ToolHostReceipt,
                ToolHostHeartbeatAnswer,
                ToolHostHeartbeatRequest,
                ToolHostClosed,
            ],
            Field(discriminator="type"),
        ],
        Field(description="What Duale AI tells an SDK Tool Host. Ignore a message whose `type` you do not know."),
    ],
)


class ToolHostRegister(BaseModel):
    """Adds registrations to this connection, or sends the SDK Tools of one that `registered` asked for."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["register"], Field(description="Type of the message.")]
    registrations: Annotated[
        Annotated[list[ToolRegistration], Field(strict=True, min_length=1)],
        Field(description="Registrations to add. Each number appears once."),
    ]


class ToolRunError(BaseModel):
    """The Tool failed. The model reads the message."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["error"], Field(description="Identifies a failure.")]
    message: Annotated[
        Annotated[StrictStr, Field(max_length=2048)],
        Field(
            description="Text that the model reads as the Tool Result. Say what failed, and what the model can do next, such as change an argument, call again later, or stop."
        ),
    ]


class ToolRunRelease(BaseModel):
    """This host does not finish the Tool Call. Another host can run it."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["release"], Field(description="Releases the Tool Call.")]
    may_have_acted: Annotated[
        StrictBool,
        Field(description="False only when the function changed nothing. True when it was stopped before its end."),
    ]


class ToolRunSuccess(BaseModel):
    """The Tool returned a value."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["success"], Field(description="Identifies a returned value.")]
    output: Annotated[
        Union[Annotated[dict[StrictStr, json_value_module.JsonValue], Field(strict=True)], StrictStr],
        Field(
            description="Value returned by the SDK Tool. `ToolRunOutputCharacters` says how long it can be, and `ToolRunOutputLevels` how deep."
        ),
    ]


class ToolHostResult(BaseModel):
    """How one run ended. Send it as soon as the run ends, then once more on each new connection until its `receipt` comes."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["result"], Field(description="Type of the message.")]
    tool_call_id: ToolRunToolCallId
    run: ToolRunRun
    result: Annotated[
        Annotated[Union[ToolRunSuccess, ToolRunError, ToolRunRelease], Field(discriminator="type")],
        Field(description="End of the run."),
    ]


class ToolHostSlots(BaseModel):
    """How many Tool Calls this host can start. Send it after each `hello`, and each time that the number changes."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["slots"], Field(description="Type of the message.")]
    offers_allowed: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)],
        Field(
            description="Number of offers received on this connection, plus the number of Tool Calls that this host can start now. A registration with a `task_id` gets every offer of its Task, whatever this number is: this host keeps those that it cannot start yet."
        ),
    ]
    stopping: Annotated[
        StrictBool, Field(description="Whether this host is about to stop: it is then offered no more Tool Calls.")
    ]


class ToolHostUnregister(BaseModel):
    """Ends one registration. Send it when the host has no run left for it."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    type: Annotated[Literal["unregister"], Field(description="Type of the message.")]
    registration: ToolRegistrationRegistration


ToolHostMessage = TypeAliasType(
    "ToolHostMessage",
    Annotated[
        Annotated[
            Union[
                ToolHostHello,
                ToolHostRegister,
                ToolHostUnregister,
                ToolHostSlots,
                ToolHostConfirm,
                ToolHostResult,
                ToolHostHeartbeat,
            ],
            Field(discriminator="type"),
        ],
        Field(
            description="What an SDK Tool Host tells Duale AI. An SDK Tool Host, or host, is one running process that provides SDK Tools. It opens a WebSocket connection and sends `hello` first. Then it sends a `heartbeat` every 3 seconds while it has a run, and every 20 seconds otherwise. When a host with runs sends nothing for 10 seconds, its Tool Calls go to another host."
        ),
    ],
)
ToolHostMessageBytes = TypeAliasType(
    "ToolHostMessageBytes",
    Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0, le=4194304)],
        Field(
            description="Size of one message of an SDK Tool Host, in bytes. Duale AI closes the connection of a host that sends a larger one."
        ),
    ],
)
ToolHostPieceBytes = TypeAliasType(
    "ToolHostPieceBytes",
    Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0, le=61440)],
        Field(
            description="Size of one WebSocket message, in bytes, in both directions. A larger message travels in binary pieces of exactly the maximum, and a smaller piece, even empty, ends it."
        ),
    ],
)
ToolRunOutputCharacters = TypeAliasType(
    "ToolRunOutputCharacters",
    Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0, le=1048576)],
        Field(
            description="Length of the output of an SDK Tool, in characters. An object counts as its JSON text, where an accented letter counts as six characters."
        ),
    ],
)
ToolRunOutputLevels = TypeAliasType(
    "ToolRunOutputLevels",
    Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0, le=198)],
        Field(description="Number of objects and lists that the output of an SDK Tool holds inside one another."),
    ],
)
