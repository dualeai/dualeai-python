"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from re import fullmatch
from typing import Annotated, Literal, Union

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
)
from pydantic.json_schema import JsonSchemaValue, SkipJsonSchema
from pydantic_core import CoreSchema
from typing_extensions import TypeAliasType

__all__: list[str] = [
    "AgentIdentityResponse",
    "CanonicalActor",
    "GroupIdentityResponse",
    "GroupMemberIdentityType",
    "GroupMembershipRule",
    "Identities",
    "IdentityKind",
    "IdentityListQuery",
    "IdentityListResponse",
    "IdentityResponse",
    "MemberState",
    "Origin",
    "ServiceAccountIdentityResponse",
    "UserIdentityResponse",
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


def _validate_unique_strings(value: object) -> object:
    if isinstance(value, list) and all(isinstance(item, str) for item in value) and (len(value) != len(set(value))):
        raise ValueError("array items must be unique")
    return value


def _validate_date_time_1(value: object) -> object:
    if not isinstance(value, str):
        if not isinstance(value, datetime):
            raise ValueError("date-time input must be an RFC 3339 string or a datetime")
        return value
    if fullmatch("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?(?:Z|[+-]\\d{2}:\\d{2})", value) is None:
        raise ValueError("string is not a canonical date-time")
    return value


CanonicalActor = TypeAliasType(
    "CanonicalActor",
    Annotated[
        Annotated[StrictStr, Field(pattern="^(user|agent|service_account):[A-Za-z0-9][A-Za-z0-9_-]*$")],
        Field(description="An identity that can act: `user:{id}`, `agent:{id}`, or `service_account:{id}`."),
    ],
)
Identities = TypeAliasType(
    "Identities",
    Annotated[
        _PortableJsonValue,
        Field(
            title="Identities",
            description="Who can act in a Tenant: users, Agent Identities, and service accounts, each written `{kind}:{id}`, as in `agent:finance`. A group never acts: it holds rights for its members.",
        ),
    ],
)


class AgentIdentityResponse(BaseModel):
    """One live Agent Identity."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    id: Annotated[StrictStr, Field(description="Stable public ID of the Agent Identity, as in `agent:{id}`.")]
    type: Annotated[Literal["agent"], Field(description="Selects the fields of an Agent Identity entry.")]
    display: Annotated[StrictStr, Field(description="Name of the Agent Identity.")]
    description: Annotated[
        Union[StrictStr, None], Field(description="Agent Identity description, or null when absent.")
    ]
    created_at: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="When the Agent Identity was created."),
    ]


class GroupMemberIdentityType(StrEnum):
    """Kind of identity that a group can contain."""

    user = "user"
    agent = "agent"
    service_account = "service_account"

    @property
    def display_title(self) -> str:
        return {
            GroupMemberIdentityType.user: "Users",
            GroupMemberIdentityType.agent: "Agent Identities",
            GroupMemberIdentityType.service_account: "Service accounts",
        }[self]

    @property
    def description(self) -> str | None:
        return {
            GroupMemberIdentityType.user: None,
            GroupMemberIdentityType.agent: None,
            GroupMemberIdentityType.service_account: None,
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "GroupMemberIdentityType",
            "type": "string",
            "oneOf": [
                {"const": "user", "title": "Users"},
                {"const": "agent", "title": "Agent Identities"},
                {"const": "service_account", "title": "Service accounts"},
            ],
            "description": "Kind of identity that a group can contain.",
        }


class GroupMembershipRule(StrEnum):
    """Who manages the group's membership."""

    manual = "manual"
    all_tenant_members = "all_tenant_members"
    all_tenant_agents = "all_tenant_agents"

    @property
    def display_title(self) -> str:
        return {
            GroupMembershipRule.manual: "Managed manually",
            GroupMembershipRule.all_tenant_members: "All workspace members (automatic)",
            GroupMembershipRule.all_tenant_agents: "All Agent Identities (automatic)",
        }[self]

    @property
    def description(self) -> str:
        return {
            GroupMembershipRule.manual: "Members are added and removed one by one.",
            GroupMembershipRule.all_tenant_members: "Every member of the Tenant belongs to this group automatically.",
            GroupMembershipRule.all_tenant_agents: "Every Agent Identity of the Tenant belongs to this group automatically, with its supplied service account.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "GroupMembershipRule",
            "type": "string",
            "oneOf": [
                {
                    "const": "manual",
                    "title": "Managed manually",
                    "description": "Members are added and removed one by one.",
                },
                {
                    "const": "all_tenant_members",
                    "title": "All workspace members (automatic)",
                    "description": "Every member of the Tenant belongs to this group automatically.",
                },
                {
                    "const": "all_tenant_agents",
                    "title": "All Agent Identities (automatic)",
                    "description": "Every Agent Identity of the Tenant belongs to this group automatically, with its supplied service account.",
                },
            ],
            "description": "Who manages the group's membership.",
        }


class Origin(StrEnum):
    """Who supplies a group, a policy, or a service account."""

    supplied = "supplied"
    tenant = "tenant"

    @property
    def display_title(self) -> str:
        return {Origin.supplied: "Supplied", Origin.tenant: "Workspace"}[self]

    @property
    def description(self) -> str:
        return {Origin.supplied: "Duale AI supplies it.", Origin.tenant: "Created in the Tenant."}[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "Origin",
            "type": "string",
            "oneOf": [
                {"const": "supplied", "title": "Supplied", "description": "Duale AI supplies it."},
                {"const": "tenant", "title": "Workspace", "description": "Created in the Tenant."},
            ],
            "description": "Who supplies a group, a policy, or a service account.",
        }


class GroupIdentityResponse(BaseModel):
    """One group that applies to the Tenant. Its origin says who supplies it."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    id: Annotated[
        Annotated[StrictStr, Field(min_length=1)],
        Field(description="Stable group ID, as in `group:{id}`. It stays the same when the group is renamed."),
    ]
    type: Annotated[Literal["group"], Field(description="Selects the fields of a group entry.")]
    display: Annotated[StrictStr, Field(description="Current group name shown to people.")]
    description: Annotated[Union[StrictStr, None], Field(description="Group description, or null when absent.")]
    created_at: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="When the group definition was created."),
    ]
    origin: Annotated[Origin, Field(description="Who supplies the group.")]
    membership_rule: GroupMembershipRule
    allowed_identity_types: Annotated[
        Annotated[
            list[GroupMemberIdentityType],
            Field(strict=True, min_length=1, json_schema_extra={"uniqueItems": True}),
            BeforeValidator(_validate_unique_strings),
        ],
        Field(description="Identity kinds that can belong to this group."),
    ]
    authorization_resource: Annotated[
        Annotated[StrictStr, Field(min_length=1)],
        Field(
            description="Resource that a policy's resource pattern matches to grant actions on this group. Renaming the group changes it."
        ),
    ]


class IdentityKind(StrEnum):
    """Kind of an entry in the list of identities and groups."""

    agent = "agent"
    user = "user"
    service_account = "service_account"
    group = "group"

    @property
    def display_title(self) -> str:
        return {
            IdentityKind.agent: "agent",
            IdentityKind.user: "user",
            IdentityKind.service_account: "service account",
            IdentityKind.group: "group",
        }[self]

    @property
    def description(self) -> str:
        return {
            IdentityKind.agent: "An Agent Identity: the identity that runs your Tasks.",
            IdentityKind.user: "A person.",
            IdentityKind.service_account: "A service account: an identity that signs in with a service token.",
            IdentityKind.group: "A group: it holds policies for its members, and never acts.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "IdentityKind",
            "type": "string",
            "oneOf": [
                {
                    "const": "agent",
                    "title": "agent",
                    "description": "An Agent Identity: the identity that runs your Tasks.",
                },
                {"const": "user", "title": "user", "description": "A person."},
                {
                    "const": "service_account",
                    "title": "service account",
                    "description": "A service account: an identity that signs in with a service token.",
                },
                {
                    "const": "group",
                    "title": "group",
                    "description": "A group: it holds policies for its members, and never acts.",
                },
            ],
            "description": "Kind of an entry in the list of identities and groups.",
        }


class IdentityListQuery(BaseModel):
    """Options for listing the identities and groups of a Tenant."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    search: Annotated[
        Union[StrictStr, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(description="Search text for the display name, ignoring case."),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    types: Annotated[
        Union[StrictStr, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(description="Kinds to list, separated by commas. Leave it empty to select every kind."),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    limit: Annotated[
        Union[
            Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=1, le=100)],
            SkipJsonSchema[None],
        ],
        BeforeValidator(_reject_explicit_null),
        Field(description="Page size.", json_schema_extra={"default": 50}),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    cursor: Annotated[
        Union[StrictStr, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(description="Opaque cursor returned as next_cursor by the previous page."),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    sort: Annotated[
        Union[Literal["created_at", "display"], SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(description="Field that orders the results.", json_schema_extra={"default": "created_at"}),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    order: Annotated[
        Union[Literal["asc", "desc"], SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(description="Sort direction.", json_schema_extra={"default": "asc"}),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    exclude: Annotated[
        Union[StrictStr, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(description="Entries to omit from every page, as `{type}:{id}` values separated by commas."),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    member: Annotated[
        Union[CanonicalActor, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(description="Identity, as `{type}:{id}`. When set, only the groups that it belongs to are listed."),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)


class ServiceAccountIdentityResponse(BaseModel):
    """One live service account."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    id: Annotated[StrictStr, Field(description="Stable ID of the service account, as in `service_account:{id}`.")]
    type: Annotated[Literal["service_account"], Field(description="Selects the fields of a service account entry.")]
    display: Annotated[StrictStr, Field(description="Name of the service account.")]
    description: Annotated[
        Union[StrictStr, None], Field(description="Service account description, or null when absent.")
    ]
    created_at: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="When the service account was created."),
    ]
    origin: Annotated[
        Origin,
        Field(
            description="Who supplies the service account. To change or delete a supplied one, change or delete the Agent Identity of the same ID."
        ),
    ]
    last_used_at: Annotated[
        Union[Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)], None],
        Field(description="When one of its tokens last signed in, or null when none did."),
    ]


class MemberState(StrEnum):
    """State of a user's membership in a Tenant."""

    active = "active"
    suspended = "suspended"
    removed = "removed"

    @property
    def display_title(self) -> str:
        return {MemberState.active: "Active", MemberState.suspended: "Suspended", MemberState.removed: "Removed"}[self]

    @property
    def description(self) -> str | None:
        return {
            MemberState.active: None,
            MemberState.suspended: "Removes the member's capabilities and keeps their assignments, so that the member can be restored.",
            MemberState.removed: "Ends the membership. Rejoining requires a new invitation.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "MemberState",
            "type": "string",
            "oneOf": [
                {"const": "active", "title": "Active"},
                {
                    "const": "suspended",
                    "title": "Suspended",
                    "description": "Removes the member's capabilities and keeps their assignments, so that the member can be restored.",
                },
                {
                    "const": "removed",
                    "title": "Removed",
                    "description": "Ends the membership. Rejoining requires a new invitation.",
                },
            ],
            "description": "State of a user's membership in a Tenant.",
        }


class UserIdentityResponse(BaseModel):
    """One user who is a member of the Tenant."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    id: Annotated[
        StrictStr,
        Field(description="Stable user ID, as in `user:{id}`. It differs from the user's ID at the identity provider."),
    ]
    type: Annotated[Literal["user"], Field(description="Selects the fields of a user entry.")]
    display: Annotated[StrictStr, Field(description="Primary email or account label shown for this member.")]
    created_at: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="When the user joined this Tenant."),
    ]
    state: MemberState


IdentityResponse = TypeAliasType(
    "IdentityResponse",
    Annotated[
        Annotated[
            Union[UserIdentityResponse, AgentIdentityResponse, ServiceAccountIdentityResponse, GroupIdentityResponse],
            Field(discriminator="type"),
        ],
        Field(
            description="One entry of the list: a user, an Agent Identity, a service account, or a group. Its `type` selects its fields."
        ),
    ],
)


class IdentityListResponse(BaseModel):
    """One page of the identities and groups that the caller can read. To list the next page, pass next_cursor with the same query, and repeat until has_more is false."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    items: Annotated[
        Annotated[list[IdentityResponse], Field(strict=True)],
        Field(description="Entries on this page, in the requested order."),
    ]
    limit: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991)], Field(description="Page size.")
    ]
    has_more: Annotated[StrictBool, Field(description="Whether another page exists.")]
    next_cursor: Annotated[
        Union[StrictStr, None],
        Field(
            description="Cursor for the next page. Pass it with the same tenant, requested types, member, search, exclusions, sort, and order. Null on the last page."
        ),
    ]
