from typing import Annotated
from pydantic import BaseModel, Field, StringConstraints, model_validator

SessionId = Annotated[str, StringConstraints(min_length=1, max_length=120, pattern=r"^[\w.-]+$")]
RequestKey = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


class AgentRequest(BaseModel):
    session_id: SessionId
    request_id: RequestKey | None = None
    allow_remote: bool = False


class ChatRequest(AgentRequest):
    message: Message


class ReportRequest(ChatRequest):
    pass


class ProjectAnalysisRequest(AgentRequest):
    project_id: int | None = None
    project_name: Annotated[str, StringConstraints(max_length=150)] | None = None
    question: Message | None = None

    @model_validator(mode="after")
    def require_project(self):
        if self.project_id is None and not self.project_name:
            raise ValueError("project id or name required")
        return self


class FactRequest(BaseModel):
    session_id: SessionId
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50, pattern=r"^[^\r\n]+$")]
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=220, pattern=r"^[^\r\n]+$")]
    expected_version: int = Field(ge=0)
    ttl_days: int = Field(default=30, ge=1, le=365)
    confirmed: bool
