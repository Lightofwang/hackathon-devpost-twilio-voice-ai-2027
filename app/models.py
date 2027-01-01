"""Pydantic request/response models and custom API error types."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class APIError(Exception):
    """Domain/API exception mapped to the unified JSON error envelope."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class SimulateCallRequest(BaseModel):
    caller_name: str = Field(default="访客", max_length=80)
    caller_phone: Optional[str] = Field(default="", max_length=32)
    utterance: str = Field(..., min_length=1, max_length=1000)
    call_id: Optional[str] = Field(default=None, max_length=64)


class OutboundCallRequest(BaseModel):
    to: str = Field(..., min_length=3, max_length=32)
    purpose: str = Field(default="appointment_reminder", max_length=64)
    appointment_id: Optional[str] = Field(default=None, max_length=64)
    message: Optional[str] = Field(default=None, max_length=500)


class InterveneRequest(BaseModel):
    agent_name: str = Field(default="店长人工坐席", max_length=64)
    message: str = Field(..., min_length=1, max_length=1000)
    outcome: Optional[str] = Field(default=None, max_length=32)
    hold_ai: bool = Field(default=True)


class AppointmentCreateRequest(BaseModel):
    customer_name: str = Field(..., min_length=1, max_length=80)
    phone: str = Field(default="", max_length=32)
    service: str = Field(..., min_length=1, max_length=80)
    start_at: str = Field(..., min_length=10, max_length=32)
    duration_min: Optional[int] = Field(default=None, ge=5, le=480)
    notes: str = Field(default="", max_length=300)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class AppointmentPatchRequest(BaseModel):
    customer_name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    phone: Optional[str] = Field(default=None, max_length=32)
    service: Optional[str] = Field(default=None, min_length=1, max_length=80)
    start_at: Optional[str] = Field(default=None, min_length=10, max_length=32)
    duration_min: Optional[int] = Field(default=None, ge=5, le=480)
    status: Optional[str] = Field(default=None, max_length=32)
    confirmation_status: Optional[str] = Field(default=None, max_length=32)
    notes: Optional[str] = Field(default=None, max_length=300)


class AppointmentRemindBatchRequest(BaseModel):
    date: str = Field(..., min_length=10, max_length=10)
    include_reminded: bool = Field(default=False)


class WaitlistCreateRequest(BaseModel):
    customer_name: str = Field(..., min_length=1, max_length=80)
    phone: str = Field(default="", max_length=32)
    service: str = Field(..., min_length=1, max_length=120)
    desired_date: str = Field(..., min_length=10, max_length=10)
    preferred_time: Optional[str] = Field(default="", max_length=8)
    duration_min: Optional[int] = Field(default=None, ge=5, le=480)
    notes: str = Field(default="", max_length=300)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class WaitlistPromoteRequest(BaseModel):
    start_at: Optional[str] = Field(default=None, min_length=10, max_length=32)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class BlackoutCreateRequest(BaseModel):
    block_date: str = Field(..., min_length=10, max_length=10)
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    reason: str = Field(default="临时停接", min_length=1, max_length=120)
    service_scope: str = Field(default="", max_length=120)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class ServiceItem(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    aliases: list[str] = Field(default_factory=list)
    duration_min: int = Field(..., ge=5, le=480)
    price: float = Field(default=0, ge=0)


class SettingsUpdateRequest(BaseModel):
    business_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    open_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    close_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    slot_step_min: Optional[int] = Field(default=None, ge=5, le=180)
    lead_time_min: Optional[int] = Field(default=None, ge=0, le=1440)
    work_days: Optional[list[int]] = Field(default=None)
    hold_audio_url: Optional[str] = Field(default=None, max_length=300)
    transfer_digits: Optional[str] = Field(default=None, max_length=16)
    services: Optional[list[ServiceItem]] = Field(default=None)
    templates: Optional[dict[str, str]] = Field(default=None)


def error_payload(code: str, message: str) -> dict[str, Any]:
    """Build standard error JSON body."""
    return {"error": {"code": code, "message": message}}
