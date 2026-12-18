"""Typed hand-off objects between agents (spec §4)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

RewardKind = Literal["blueprint", "money", "title", "item"]
RewardSource = Literal["admin", "random"]
ActionName = Literal["broadcast", "start_contest", "end_contest", "start_boost", "give_rewards"]


class RewardSpec(BaseModel):
    rank: int = Field(ge=1, le=10)
    kind: RewardKind
    value: str = Field(description="blueprint:<id> | money amount | title id | item id like diamond / rod:<id>")
    amount: int = 1
    source: RewardSource = Field(description="admin = the admin asked for it; random = picked by a random tool")
    pick_id: str | None = Field(default=None, description="id returned by pick_random_* when source=random")
    contest: int = Field(default=1, ge=1, le=10,
                         description="which contest of this plan the reward is for: 1 = the first start_contest, 2 = the second ...")


class PlanAction(BaseModel):
    action: ActionName
    args: dict[str, Any] = Field(default_factory=dict, description=(
        "Exact keys per action: "
        "broadcast={message}; "
        "start_contest={type: count|length|rare|first, minutes: 1-60, fish?: fish id (required for length/first)}; "
        "end_contest={}; "
        "start_boost={kind: exp|sell, multiplier: >1 and <=2, minutes: 1-60}; "
        "give_rewards={} (rewards come from the plan's rewards list)"))
    delay_minutes: int = Field(default=0, ge=0, le=1440, description=(
        "minutes after the admin approves the plan. For start_contest this IS the contest start time. "
        "Actions must be listed in time order."))
    expected: str = Field(description="what the Auditor should be able to read back afterwards")


class Plan(BaseModel):
    summary: str
    reasoning: str = Field(description="why this plan, citing the data that was read")
    actions: list[PlanAction]
    rewards: list[RewardSpec] = []
    risks: list[str] = []


class TaskResult(BaseModel):
    status: Literal["done", "blocked", "plan_proposed", "rejected"]
    message: str
    plan: Plan | None = None
    steps: int = 0
    llm_calls: int = 0
