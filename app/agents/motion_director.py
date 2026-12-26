"""Agent 2: Motion Director Agent — analyzes each photo and emits a strict locked-camera MotionPlan."""
from __future__ import annotations

from pathlib import Path

from app.config import Settings, StudioYamlConfig
from app.db.models import SourceAsset
from app.providers.llm.gemini_client import GeminiVisionClient
from app.schemas.agents import CameraLockSpec, MotionPlan, MovableElementSpec


GLOBAL_NEGATIVE_PROMPT = (
    "camera movement, panning, tilting, zooming, dolly, tracking shot, handheld shake, "
    "transitions, fades, cuts, text, subtitles, captions, watermark, logo, color grading, "
    "cinematic filter, lens flare, bokeh shift, dramatic lighting shift, fantasy elements, "
    "added objects, artificial cinematic effects, artificial camera movement, composition change, "
    "lighting change, exposure shift, focus change, perspective change, exaggerated wind, "
    "morphing trees, melting rocks, warped horizon, plastic texture, flicker, strobing, "
    "unnatural AI animation, hyperlapse, timelapse"
)


class MotionDirectorAgent:
    """Identifies naturally movable elements vs. locked static elements and writes scene-specific prompts."""

    name = "motion_director"

    def __init__(self, settings: Settings, studio_cfg: StudioYamlConfig) -> None:
        self.settings = settings
        self.studio_cfg = studio_cfg

    @staticmethod
    def _scene_text(asset: SourceAsset, category_label: str | None) -> str:
        metadata = asset.metadata_json or {}
        photo_analysis = metadata.get("photo_analysis") or {}
        signals = photo_analysis.get("signals") or {}
        extra = metadata.get("alt_text") or metadata.get("tags") or metadata.get("scene") or ""
        if isinstance(extra, list):
            extra = " ".join(str(value) for value in extra)
        return " ".join((asset.title, asset.description or "", category_label or "", str(extra),
                         " ".join(signals.get("possible_movable_elements", [])))).lower()

    def _photo_elements(self, asset: SourceAsset, configured_movable: list[str],
                        configured_static: list[str], category_label: str | None) -> tuple[list[str], list[str]]:
        """Use listing cues and category defaults to keep motion suggestions tied to the selected photo."""
        text = self._scene_text(asset, category_label)
        groups = {
            "vegetation": ("forest", "woodland", "tree", "pine", "leaf", "leaves", "foliage", "branch"),
            "water": ("water", "lake", "river", "stream", "ocean", "sea", "wave", "shore", "coast"),
            "sky": ("cloud", "sky", "overcast"),
            "mist": ("mist", "fog", "haze"),
            "rain": ("rain", "drizzle", "raindrop", "wet"),
            "grass": ("grass", "meadow", "field", "reed", "vegetation"),
        }
        elements = {
            "vegetation": ["leaves", "pine_needles", "branches", "wet_leaves"],
            "water": ["water_surface", "water_ripples", "ripples", "waves", "sea_foam"],
            "sky": ["clouds"],
            "mist": ["drifting_fog", "light_mist"],
            "rain": ["rain", "wet_leaves"],
            "grass": ["tall_grass", "grass", "reeds", "coastal_grass"],
        }
        detected_groups = [name for name, cues in groups.items() if any(cue in text for cue in cues)]
        if detected_groups:
            movable = []
            for group in detected_groups:
                preferred = [element for element in configured_movable if element in elements[group]]
                for element in (preferred or elements[group])[:2]:
                    if element not in movable:
                        movable.append(element)
            for element in configured_movable:
                if len(movable) >= 4:
                    break
                if element not in movable:
                    movable.append(element)
        else:
            movable = list(configured_movable[:4])
        if not movable:
            movable = ["leaves"]

        static_by_group = {
            "vegetation": ["tree_trunks", "forest_floor", "ground"],
            "water": ["shoreline", "riverbank", "rocks"],
            "sky": ["horizon", "mountain_peaks", "ridge_lines"],
            "mist": ["trees", "terrain", "horizon"],
            "rain": ["ground", "rocks", "tree_trunks"],
            "grass": ["ground", "stones", "tree_trunks"],
        }
        static = list(dict.fromkeys([
            *configured_static[:4],
            *(item for group in detected_groups for item in static_by_group[group]),
        ]))[:6]
        return movable, static

    @staticmethod
    def _prompt_text(asset: SourceAsset, scene_summary: str, movable: list[MovableElementSpec],
                     static_locked: list[str], lighting: str, duration_sec: float) -> str:
        movable_phrase = "; ".join(
            f"{item.element.replace('_', ' ')}: {item.motion_type}, {item.intensity.replace('_', ' ')}"
            for item in movable
        )
        static_phrase = ", ".join(item.replace("_", " ") for item in static_locked) or "all other visible scene geometry"
        return (
            f"Create one continuous {duration_sec:.1f}-second photorealistic nature video from the supplied original photograph, "
            f"'{asset.title}'. Visible scene: {scene_summary}. {lighting} Preserve the photograph's exact framing, "
            "composition, perspective, color, exposure, focus, and lighting. Keep a stationary camera, with the camera "
            "completely stationary on a locked tripod for the entire clip: no pan, tilt, zoom, shake, dolly, reframing, "
            "or parallax. Animate only "
            f"the naturally movable elements already visible in the photo: {movable_phrase}. Keep these visible structures "
            f"rigid and unchanged: {static_phrase}. All remaining pixels and objects stay fixed. Use slow, subtle, "
            "physically plausible environmental movement and realistic photorealistic texture. No transitions or cuts, "
            "captions, subtitles, labels, or watermarks. "
            "Do not add, remove, replace, or invent any object, subject, light source, text, or effect."
        )

    def _deterministic_plan(self, asset: SourceAsset, duration_sec: float) -> MotionPlan:
        cat = self.studio_cfg.get_category(asset.category)
        configured_movable = cat.movable_elements if cat else ["leaves", "clouds", "water_surface"]
        configured_static = cat.static_elements if cat else ["rocks", "tree_trunks", "horizon", "ground"]
        ambient_tags = cat.ambient_tags if cat else ["nature", "ambient"]
        movable_names, static_names = self._photo_elements(
            asset, list(configured_movable), list(configured_static), cat.label if cat else None
        )

        motion_verb_map = {
            "leaves": ("very gentle wind sway", "very_subtle"),
            "pine_needles": ("barely perceptible breeze shimmer", "very_subtle"),
            "branches": ("slow gentle sway in light breeze", "subtle"),
            "tall_grass": ("soft natural ripple in light wind", "subtle"),
            "grass": ("soft natural ripple in light wind", "subtle"),
            "reeds": ("slow gentle sway", "subtle"),
            "coastal_grass": ("gentle coastal breeze movement", "subtle"),
            "rain": ("steady natural light rainfall falling softly", "subtle"),
            "wet_leaves": ("subtle trembling from falling raindrops", "very_subtle"),
            "water_surface": ("calm slow natural ripples", "subtle"),
            "water_ripples": ("barely perceptible nocturnal ripples", "very_subtle"),
            "ripples": ("soft organic concentric ripples", "subtle"),
            "waves": ("slow peaceful ocean waves rolling softly onto shore", "gentle"),
            "sea_foam": ("subtle receding foam motion", "subtle"),
            "clouds": ("very slow natural cloud drift", "very_subtle"),
            "drifting_fog": ("slow quiet mist drifting gently", "very_subtle"),
            "light_mist": ("extremely subtle drifting forest mist", "very_subtle"),
            "shadows": ("barely perceptible soft shadow shift", "very_subtle"),
        }

        movable_specs = [
            MovableElementSpec(
                element=el,
                motion_type=motion_verb_map.get(el, ("subtle natural ambient motion", "very_subtle"))[0],
                intensity=motion_verb_map.get(el, ("subtle natural ambient motion", "very_subtle"))[1],  # type: ignore[arg-type]
                direction_hint="consistent gentle natural direction",
            )
            for el in movable_names[:4]
        ]
        scene_summary = asset.description or (cat.label if cat else asset.category.replace("_", " "))
        lighting = "Preserve the exact original natural lighting, shadows, colors, and exposure."
        prompt = self._prompt_text(
            asset, scene_summary, movable_specs, static_names, lighting,
            max(10.0, min(15.0, duration_sec)),
        )
        return MotionPlan(
            planner_backend="deterministic_rules",
            category=asset.category,
            source_asset_id=asset.id,
            scene_summary=f"{asset.title}: {scene_summary}",
            lighting_and_atmosphere=lighting,
            movable_elements=movable_specs,
            static_locked_elements=static_names,
            camera_lock=CameraLockSpec(),
            duration_sec=max(10.0, min(15.0, duration_sec)),
            aspect_ratio="9:16",
            ambient_audio_tags=ambient_tags,
            prompt_text=prompt,
            negative_prompt_text=GLOBAL_NEGATIVE_PROMPT,
            authenticity_preservation_notes=(
                "Strict composition/exposure preservation enforced. "
                "Generated via deterministic category rules (set GEMINI_API_KEY for scene-specific vision analysis)."
            ),
        )

    def _vision_plan(self, asset: SourceAsset, image_path: Path, duration_sec: float) -> MotionPlan:
        client = GeminiVisionClient(self.settings.gemini_api_key, self.settings.gemini_model)
        cat = self.studio_cfg.get_category(asset.category)
        instruction = f"""
You are the Motion Director Agent for a minimalist photorealistic nature video studio.
Analyze the attached nature photograph (category: {cat.label if cat else asset.category}, title: {asset.title}).
Return ONLY a valid JSON object matching these exact keys:
- "scene_summary": string (1 crisp sentence describing what is actually visible)
- "lighting_and_atmosphere": string (describe natural lighting to preserve)
- "movable_elements": array of 1 to 4 objects, each with:
  - "element": string (ONLY elements truly visible in this photo, e.g. leaves, water, clouds, rain, fog, grass)
  - "motion_type": string (very subtle realistic ambient movement)
  - "intensity": one of "very_subtle", "subtle", "gentle"
  - "direction_hint": string
- "static_locked_elements": array of strings (rocks, trunks, peaks, road, horizon, etc. visible in this photo that MUST stay rigidly fixed)
- "ambient_audio_tags": array of 2 to 4 lowercase single-word nature sound tags (e.g. ["rain", "forest", "wind"])
- "prompt_text": string (concise image-to-video prompt instructing locked tripod camera, zero zoom/pan/filters/text, preserving exact photograph appearance and animating only the listed movable elements)
- "authenticity_preservation_notes": string (specific risks to avoid so AI doesn't warp static geometry)

STRICT RULES:
- Never invent elements not visible in the photo.
- Never allow camera movement, zoom, pan, tilt, shake, cuts, captions, color grading, or fantasy motion.
"""
        raw = client.generate_json_from_images(instruction.strip(), [image_path], temperature=0.15)
        movable = [MovableElementSpec.model_validate(item) for item in raw.get("movable_elements", [])][:4]
        if not movable:
            return self._deterministic_plan(asset, duration_sec)
        return MotionPlan(
            planner_backend="gemini_vision",
            category=asset.category,
            source_asset_id=asset.id,
            scene_summary=str(raw.get("scene_summary") or asset.title),
            lighting_and_atmosphere=str(raw.get("lighting_and_atmosphere") or "Preserve original natural lighting."),
            movable_elements=movable,
            static_locked_elements=[str(x) for x in raw.get("static_locked_elements", ["horizon", "terrain"])],
            camera_lock=CameraLockSpec(),
            duration_sec=max(10.0, min(15.0, duration_sec)),
            aspect_ratio="9:16",
            ambient_audio_tags=[str(x).lower() for x in raw.get("ambient_audio_tags", [])][:5],
            prompt_text=self._prompt_text(
                asset,
                str(raw.get("scene_summary") or asset.description or asset.title),
                movable,
                [str(x) for x in raw.get("static_locked_elements", ["horizon", "terrain"])],
                str(raw.get("lighting_and_atmosphere") or "Preserve original natural lighting."),
                max(10.0, min(15.0, duration_sec)),
            ),
            negative_prompt_text=GLOBAL_NEGATIVE_PROMPT,
            authenticity_preservation_notes=str(raw.get("authenticity_preservation_notes") or "Keep static geometry locked."),
        )

    def run(
        self,
        asset: SourceAsset,
        cropped_image_path: Path | None,
        duration_sec: float = 12.0,
        use_vision: bool = True,
    ) -> MotionPlan:
        if use_vision and self.settings.gemini_api_key and cropped_image_path and cropped_image_path.exists():
            try:
                return self._vision_plan(asset, cropped_image_path, duration_sec)
            except Exception:
                # Fall back cleanly to deterministic rule-based planner without losing strict lock constraints
                plan = self._deterministic_plan(asset, duration_sec)
                plan.authenticity_preservation_notes += " (Gemini vision call failed; used deterministic fallback.)"
                return plan
        return self._deterministic_plan(asset, duration_sec)
