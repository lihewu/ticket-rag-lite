"""只接收采集端的结构化快照。工作日判断使用固定的北京时间。"""
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import re

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
import yaml

from src.config import PROJECT_ROOT

HERE = Path(__file__).resolve().parent
LOCAL = PROJECT_ROOT / ".ticket_bot"
CHINA = timezone(timedelta(hours=8))
SLA = timedelta(minutes=10)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


class Snapshot(Model):
    model_config = ConfigDict(strict=True)
    group_id: str = Field(min_length=1, max_length=256, repr=False)
    group_name: str = Field(min_length=1, max_length=256, repr=False)
    ticket_id: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    first_sender_id: str = Field(default="", max_length=256, repr=False)
    first_sender: str = Field(default="", max_length=128, repr=False)
    first_message: str = Field(default="", max_length=2048, repr=False)
    assigned_at: AwareDatetime
    observed_at: AwareDatetime
    human_replied: bool | None = None
    paused: bool = False
    description: str = Field(default="", max_length=16000, repr=False)
    product: str = Field(default="", max_length=48, repr=False)

    @model_validator(mode="after")
    def ordered(self):
        if self.observed_at < self.assigned_at:
            raise ValueError("采集时间早于派单时间")
        return self


class Policy(Model):
    group_pattern: str = Field(min_length=1)
    processing_pattern: str = Field(min_length=1)
    dispatch_sender: str = Field(min_length=1)
    dispatch_pattern: str = Field(min_length=1)
    dispatch_sender_ids: list[str]
    dry_run: bool = Field(strict=True)
    delay_seconds: int = Field(strict=True, gt=0, lt=600)
    max_reply_chars: int = Field(strict=True, gt=0, le=180)
    fallback: str = Field(min_length=1)
    weekdays: list[int]
    start_time: time
    end_time: time
    days_off: set[date]
    extra_workdays: set[date]

    @model_validator(mode="after")
    def validate_rules(self):
        if not self.dry_run:
            raise ValueError("当前版本只支持观察模式")
        if self.start_time >= self.end_time or self.start_time.tzinfo or self.end_time.tzinfo:
            raise ValueError("请使用同日的本地工作时间")
        if not set(self.weekdays) <= set(range(1, 8)) or self.extra_workdays & self.days_off:
            raise ValueError("工作日配置冲突")
        if len(self.fallback) > self.max_reply_chars or not all(self.dispatch_sender_ids):
            raise ValueError("检查兜底话术及派单来源")
        if "subject" not in re.compile(self.group_pattern).groupindex:
            raise ValueError("群名规则须提取 subject")
        if re.compile(self.processing_pattern).match("") or re.compile(self.dispatch_pattern).match(""):
            raise ValueError("状态或派单规则不能匹配空文本")
        return self

    def matches(self, event: Snapshot):
        match = re.fullmatch(self.group_pattern, event.group_name)
        return bool(match and match["subject"].strip()
                    and event.first_sender == self.dispatch_sender
                    and re.match(self.dispatch_pattern, event.first_message)
                    and (not self.dispatch_sender_ids
                         or event.first_sender_id in self.dispatch_sender_ids))

    def working(self, instant: datetime):
        now = instant.astimezone(CHINA)
        day = now.date()
        working_day = day in self.extra_workdays or now.isoweekday() in self.weekdays
        return working_day and day not in self.days_off and self.start_time <= now.time() < self.end_time


class Guidance(Model):
    keywords: list[str] = Field(min_length=1)
    summary: str = Field(min_length=1, max_length=40)
    reply: str = Field(min_length=1, max_length=180)


def load_policy(path=None):
    path = path or HERE / "config.yaml"
    policy = Policy.model_validate(yaml.safe_load(path.read_text("utf-8-sig")))
    raw = yaml.safe_load((HERE / "log_guidance_playbook.yaml").read_text("utf-8-sig"))
    book = {name: Guidance.model_validate(item) for name, item in raw.items()}
    return policy, book
