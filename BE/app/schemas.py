from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    ValidationInfo,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.models import DoseResponseType, DoseStatus, GroupRole, MobilityLevel, Sex


Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=150),
]
Password = Annotated[str, Field(min_length=10, max_length=128)]
MedicationName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]
DoseUnit = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=50),
]


def validate_account_phone(value: str) -> str:
    if value and not re.fullmatch(r"0[0-9]{9}", value):
        raise ValueError("Số điện thoại phải gồm đúng 10 chữ số và bắt đầu bằng 0")
    return value


AccountPhone = Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(validate_account_phone)]


class ResponseModel(BaseModel):
    @field_validator("*", mode="after")
    @classmethod
    def ensure_timestamp_offset(cls, value: object) -> object:
        # SQLite reloads UTC timestamps without tzinfo. Response timestamps
        # must identify their instant; never apply this to request models or
        # to date/local-clock fields. PostgreSQL aware values stay unchanged.
        if isinstance(value, datetime) and value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value


class ORMModel(ResponseModel):
    model_config = ConfigDict(from_attributes=True)


class AccountRegister(BaseModel):
    full_name: Name
    email: EmailStr
    password: Password
    phone: AccountPhone | None = None


class CaregiverRegister(BaseModel):
    full_name: Name
    email: EmailStr
    password: Password
    phone: AccountPhone | None = None
    invitation_token: str = Field(min_length=32, max_length=300)


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: Name
    phone: AccountPhone | None = None


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: Password


class LoginRequest(BaseModel):
    email: EmailStr | Literal["admin"]
    password: str = Field(min_length=1, max_length=128)


class TelegramLinkRequest(BaseModel):
    link_code: str = Field(min_length=16, max_length=200)


class TelegramLinkOut(ResponseModel):
    deep_link: str
    expires_at: datetime


class UserOut(ORMModel):
    system_role: Literal["ADMIN", "USER"] = "USER"
    id: uuid.UUID
    email: EmailStr
    full_name: str
    phone: str | None
    telegram_linked: bool = False
    telegram_delivery_configured: bool = False
    telegram_link_configured: bool = False


class GroupSummary(ORMModel):
    id: uuid.UUID
    name: str
    role: GroupRole


class CareGroupCreate(BaseModel):
    name: Name


class RoomCodeCreate(BaseModel):
    password: Password | None = None


class RoomJoin(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=32, max_length=100)]
    password: Password | None = None


class RoomCodeOut(ResponseModel):
    code: str
    expires_at: datetime


class AuthOut(BaseModel):
    user: UserOut
    groups: list[GroupSummary]
    default_group_id: uuid.UUID | None


class MessageOut(BaseModel):
    message: str


class InvitationAccepted(MessageOut):
    group_id: uuid.UUID


class MemberOut(ResponseModel):
    user_id: uuid.UUID
    full_name: str
    email: EmailStr
    role: GroupRole
    joined_at: datetime
    telegram_linked: bool = False


class InvitationCreate(BaseModel):
    email: EmailStr
    expires_in_hours: int = Field(default=72, ge=1, le=720)


class InvitationCreated(ResponseModel):
    id: uuid.UUID
    email: EmailStr
    expires_at: datetime
    invitation_token: str
    invitation_url: str


class InvitationPublic(ResponseModel):
    email: EmailStr
    care_group_name: str
    expires_at: datetime
    valid: bool


class InvitationOut(ORMModel):
    id: uuid.UUID
    email: EmailStr
    role: GroupRole
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ElderCreate(BaseModel):
    full_name: Name
    date_of_birth: date
    sex: Sex
    height_cm: Decimal = Field(ge=30, le=250, max_digits=5, decimal_places=2)
    weight_kg: Decimal = Field(ge=1, le=400, max_digits=5, decimal_places=2)
    diagnosed_conditions: list[str] = Field(default_factory=list, max_length=100)
    current_medications_note: str | None = Field(default=None, max_length=3000)
    mobility_level: MobilityLevel
    sleep_habits: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    emergency_contact_name: Name
    emergency_contact_phone: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]

    @field_validator("emergency_contact_phone")
    @classmethod
    def validate_contact_phone(cls, value: str) -> str:
        if not re.fullmatch(r"0[0-9]{9}", value):
            raise ValueError("Số điện thoại khẩn cấp phải gồm đúng 10 chữ số và bắt đầu bằng 0")
        return value

    @field_validator("sex")
    @classmethod
    def validate_sex(cls, value: Sex) -> Sex:
        if value == Sex.UNDISCLOSED:
            raise ValueError("Hãy chọn giới tính")
        return value

    @field_validator("date_of_birth")
    @classmethod
    def validate_birth_date(cls, value: date | None) -> date | None:
        if value is None:
            raise ValueError("Hãy nhập ngày sinh")
        if value > datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date():
            raise ValueError("date_of_birth must not be in the future")
        return value

    @field_validator("diagnosed_conditions")
    @classmethod
    def clean_conditions(cls, value: list[str]) -> list[str]:
        result = [item.strip() for item in value if item.strip()]
        if any(len(item) > 200 for item in result):
            raise ValueError("Each diagnosed condition must be at most 200 characters")
        return list(dict.fromkeys(result))


class ElderUpdate(BaseModel):
    full_name: Name | None = None
    date_of_birth: date | None = None
    sex: Sex | None = None
    height_cm: Decimal | None = Field(default=None, ge=30, le=250, max_digits=5, decimal_places=2)
    weight_kg: Decimal | None = Field(default=None, ge=1, le=400, max_digits=5, decimal_places=2)
    diagnosed_conditions: list[str] | None = Field(default=None, max_length=100)
    current_medications_note: str | None = Field(default=None, max_length=3000)
    mobility_level: MobilityLevel | None = None
    sleep_habits: str | None = Field(default=None, max_length=2000)
    emergency_contact_name: str | None = Field(default=None, max_length=150)
    emergency_contact_phone: str | None = Field(default=None, max_length=30)
    is_active: bool | None = None

    @field_validator("emergency_contact_name", "emergency_contact_phone")
    @classmethod
    def validate_contact(cls, value: str | None, info: ValidationInfo) -> str:
        if not value or not value.strip():
            raise ValueError("Không được bỏ trống liên hệ khẩn cấp")
        value = value.strip()
        return ElderCreate.validate_contact_phone(value) if info.field_name == "emergency_contact_phone" else value

    @field_validator("date_of_birth")
    @classmethod
    def validate_birth_date(cls, value: date | None) -> date | None:
        return ElderCreate.validate_birth_date(value)

    @field_validator("sex")
    @classmethod
    def validate_sex(cls, value: Sex | None) -> Sex:
        if value is None:
            raise ValueError("Hãy chọn giới tính")
        return ElderCreate.validate_sex(value)

    @field_validator("sleep_habits")
    @classmethod
    def validate_sleep_habits(cls, value: str | None) -> str:
        if not value or not value.strip():
            raise ValueError("Hãy nhập thói quen ngủ")
        return value.strip()

    @model_validator(mode="before")
    @classmethod
    def reject_null_for_required_fields(cls, value: object) -> object:
        if isinstance(value, dict):
            required = {"full_name", "date_of_birth", "sex", "height_cm", "weight_kg", "mobility_level", "sleep_habits", "diagnosed_conditions", "is_active"}
            invalid = sorted(field for field in required if field in value and value[field] is None)
            if invalid:
                raise ValueError(f"These fields cannot be null: {', '.join(invalid)}")
        return value

    @field_validator("diagnosed_conditions")
    @classmethod
    def clean_conditions(cls, value: list[str] | None) -> list[str] | None:
        return ElderCreate.clean_conditions(value) if value is not None else None


class ElderOut(ORMModel):
    id: uuid.UUID
    group_id: uuid.UUID
    full_name: str
    date_of_birth: date | None
    sex: Sex
    height_cm: Decimal | None
    weight_kg: Decimal | None
    diagnosed_conditions: list[str] | None
    current_medications_note: str | None
    mobility_level: MobilityLevel | None
    sleep_habits: str | None
    emergency_contact_name: str | None
    emergency_contact_phone: str | None
    is_active: bool
    can_view_medications: bool
    can_confirm_doses: bool
    can_view_diagnoses: bool
    created_at: datetime
    updated_at: datetime


class AssignmentUpsert(BaseModel):
    can_view_medications: bool = True
    can_confirm_doses: bool = True
    can_view_diagnoses: bool = False

    @model_validator(mode="after")
    def confirmation_requires_medication_access(self) -> AssignmentUpsert:
        if self.can_confirm_doses and not self.can_view_medications:
            raise ValueError("can_confirm_doses requires can_view_medications")
        return self


class AssignmentOut(ORMModel):
    elder_id: uuid.UUID
    caregiver_user_id: uuid.UUID
    can_view_medications: bool
    can_confirm_doses: bool
    can_view_diagnoses: bool
    created_at: datetime


class ScheduleCreate(BaseModel):
    medication_name: MedicationName
    dose_amount: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    dose_unit: DoseUnit
    instructions: str | None = Field(default=None, max_length=3000)
    start_date: date
    end_date: date | None = None
    time_of_day: time
    days_of_week: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1, max_length=7)
    timezone: str = Field(default="Asia/Ho_Chi_Minh", min_length=1, max_length=64)
    reminder_offsets_minutes: list[int] = Field(default_factory=lambda: [0, 15, 30, 45])
    escalation_after_minutes: int = Field(default=60, ge=1, le=1440)
    assigned_caregiver_user_id: uuid.UUID | None = None

    @field_validator("time_of_day")
    @classmethod
    def validate_local_clock(cls, value: time) -> time:
        if value.tzinfo is not None:
            raise ValueError("time_of_day must be a local clock without UTC offset; use timezone separately")
        return value

    @field_validator("days_of_week")
    @classmethod
    def validate_days(cls, value: list[int]) -> list[int]:
        if any(day < 0 or day > 6 for day in value):
            raise ValueError("days_of_week values must be between 0 (Monday) and 6 (Sunday)")
        return sorted(set(value))

    @field_validator("reminder_offsets_minutes")
    @classmethod
    def validate_offsets(cls, value: list[int]) -> list[int]:
        normalized = sorted(set(value))
        if not normalized or normalized[0] != 0:
            raise ValueError("reminder_offsets_minutes must begin with 0")
        if len(normalized) > 10 or any(item < 0 or item > 1440 for item in normalized):
            raise ValueError("Invalid reminder offsets")
        return normalized

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Unknown IANA timezone") from exc
        return value

    @model_validator(mode="after")
    def validate_dates_and_escalation(self) -> ScheduleCreate:
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        if self.escalation_after_minutes <= self.reminder_offsets_minutes[-1]:
            raise ValueError("escalation must occur after the final reminder")
        return self


class ScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    medication_name: MedicationName | None = None
    dose_amount: Decimal | None = Field(default=None, gt=0, max_digits=8, decimal_places=2)
    dose_unit: DoseUnit | None = None
    instructions: str | None = Field(default=None, max_length=3000)
    end_date: date | None = None
    time_of_day: time | None = None
    days_of_week: list[int] | None = Field(default=None, min_length=1, max_length=7)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    reminder_offsets_minutes: list[int] | None = None
    escalation_after_minutes: int | None = Field(default=None, ge=1, le=1440)
    assigned_caregiver_user_id: uuid.UUID | None = None

    @field_validator("time_of_day")
    @classmethod
    def validate_local_clock(cls, value: time | None) -> time | None:
        return ScheduleCreate.validate_local_clock(value) if value is not None else None

    @model_validator(mode="before")
    @classmethod
    def reject_null_for_required_fields(cls, value: object) -> object:
        if isinstance(value, dict):
            required = {
                "medication_name",
                "dose_amount",
                "dose_unit",
                "time_of_day",
                "days_of_week",
                "timezone",
                "reminder_offsets_minutes",
                "escalation_after_minutes",
            }
            invalid = sorted(field for field in required if field in value and value[field] is None)
            if invalid:
                raise ValueError(f"These fields cannot be null: {', '.join(invalid)}")
        return value

    @field_validator("days_of_week")
    @classmethod
    def validate_days(cls, value: list[int] | None) -> list[int] | None:
        return ScheduleCreate.validate_days(value) if value is not None else None

    @field_validator("reminder_offsets_minutes")
    @classmethod
    def validate_offsets(cls, value: list[int] | None) -> list[int] | None:
        return ScheduleCreate.validate_offsets(value) if value is not None else None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        return ScheduleCreate.validate_timezone(value) if value is not None else None


class ScheduleArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schedule_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class ScheduleOut(ResponseModel):
    id: uuid.UUID
    elder_id: uuid.UUID
    medication_id: uuid.UUID
    medication_name: str
    dose_amount: Decimal
    dose_unit: str
    instructions: str | None
    start_date: date
    end_date: date | None
    time_of_day: time
    days_of_week: list[int]
    timezone: str
    reminder_offsets_minutes: list[int]
    escalation_after_minutes: int
    assigned_caregiver_user_id: uuid.UUID | None
    is_active: bool


class DoseResponseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: DoseResponseType
    reason_code: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=2000)
    administered_at: datetime | None = None

    @field_validator("reason_code", "note")
    @classmethod
    def clean_response_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def validate_response(self) -> DoseResponseCreate:
        if self.status == DoseResponseType.CANNOT_ADMINISTER and not self.reason_code:
            raise ValueError("reason_code is required when medicine cannot be administered")
        if self.status == DoseResponseType.ADMINISTERED and self.reason_code:
            raise ValueError("reason_code is only allowed when medicine cannot be administered")
        if self.administered_at and self.administered_at.tzinfo is None:
            raise ValueError("administered_at must include a timezone")
        if self.status == DoseResponseType.CANNOT_ADMINISTER and self.administered_at:
            raise ValueError("administered_at is only allowed for administered medicine")
        return self


class DoseResponseOut(ORMModel):
    id: uuid.UUID
    responded_by_user_id: uuid.UUID
    responded_by_name: str | None = None
    response_type: DoseResponseType
    administered_at: datetime | None
    reason: str | None
    notes: str | None
    responded_at: datetime


class DoseOccurrenceOut(ResponseModel):
    id: uuid.UUID
    elder_id: uuid.UUID
    elder_name: str
    schedule_id: uuid.UUID
    medication_name: str
    dose_amount: Decimal
    dose_unit: str
    instructions: str | None
    scheduled_for: datetime
    status: DoseStatus
    reminder_count: int
    can_respond: bool
    response: DoseResponseOut | None
