"""The five user-facing specialist roles in Nature Studio."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentDefinition:
    id: str
    title: str
    tab: str
    implementation: tuple[str, ...]


AGENT_REGISTRY = (
    AgentDefinition(
        "photography_researcher", "Photography Researcher", "projects", ("ResearchAgent",)
    ),
    AgentDefinition(
        "video_production_specialist", "Video Production Specialist", "projects",
        ("MotionDirectorAgent", "VideoProductionAgent"),
    ),
    AgentDefinition("sound_researcher", "Sound Researcher", "projects", ("SoundResearchAgent",)),
    AgentDefinition("final_video_editor", "Final Video Editor", "projects", ("FinalVideoEditorAgent",)),
    AgentDefinition(
        "publishing_performance_analyst", "Publishing & Performance Analyst", "performance",
        ("PublishingPerformanceAgent",),
    ),
)

PROJECT_AGENT_IDS = tuple(agent.id for agent in AGENT_REGISTRY if agent.tab == "projects")
PERFORMANCE_AGENT_IDS = tuple(agent.id for agent in AGENT_REGISTRY if agent.tab == "performance")
