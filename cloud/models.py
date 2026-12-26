"""采集协议只接收游戏状态，不接收 LCU 地址、凭据或原始客户端响应。"""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Name = Annotated[str, Field(max_length=128)]
Identifier = Annotated[int, Field(ge=0, le=2**63 - 1)]
Notes = Annotated[str, Field(max_length=2000)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Tags = Annotated[list[Tag], Field(max_length=30)]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Payload):
    username: Name
    password: Annotated[str, Field(max_length=256)]


class Password(Payload):
    old_password: Annotated[str, Field(max_length=256)]
    new_password: Annotated[str, Field(min_length=12, max_length=256)]


class Pair(Payload):
    code: Name
    name: Name


class Reasons(Payload):
    reasons: Tags


class TagChange(Payload):
    original: Tag | None = None
    name: Tag | None = None


class Entry(Payload):
    tags: Tags = Field(default_factory=list)
    name: Name | None = None
    tagline: Name | None = None
    puuid: Name | None = None
    summoner_id: Identifier | None = None
    notes: Notes = ""


class Patch(Payload):
    tags: Tags | None = None
    notes: Notes | None = None


class Bulk(Payload):
    tags: Tags = Field(default_factory=list)
    text: Annotated[str, Field(max_length=64000)]
    notes: Notes = ""


class Teammate(Payload):
    name: Name | None = None
    puuid: Name | None = None
    summoner_id: Identifier | None = None
    position: Name = ""


class Player(Teammate):
    champion: Name = "-"
    kda: Name = "-"
    is_me: bool = False
    is_me_team: bool = False


class Game(Payload):
    game_id: Identifier | Name | None = None
    local_id: Name = ""
    ts: datetime
    mode: Name | None = None
    my_win: bool | None = None
    source: Name = "eog"
    players: list[Player] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def has_key(self):
        if not (str(self.game_id or "").strip() or self.local_id.strip()):
            raise ValueError("对局缺少唯一标识")
        return self


class PendingHit(Payload):
    match_key: Name = Field(min_length=1)
    entry_id: Identifier
    ts: datetime


class Sync(Payload):
    pending_hits: list[PendingHit] = Field(default_factory=list, max_length=100)
    connected: bool
    phase: Name | None = None
    me: Name = ""
    match_key: Name = ""
    teammates: list[Teammate] = Field(default_factory=list, max_length=32)
    games: list[Game] = Field(default_factory=list, max_length=30)
    revision: int = -1
