"""Photo recommendation ranking, thumbnails, deduplication, and official API usage."""
from pathlib import Path
import shutil

from PIL import Image, ImageOps
from app.agents.research_agent import ResearchAgent
from app.config import get_settings, get_studio_config
from app.db.models import PhotoRecommendation, SourceAsset
from app.db.session import get_session_factory
from app.providers.stock.unsplash import UnsplashPhotoProvider
from app.storage import get_storage
from tests.conftest import make_textured_nature_like_fixture


def test_local_folder_recommendations_rank_all_nested_photos_and_deduplicate(isolated_env: Path):
    settings = get_settings()
    folder = settings.resolve_path(settings.photos_inbox_dir) / "dark_forest" / "nested"
    first = make_textured_nature_like_fixture(folder / "cedar_canopy.jpg", seed=21)
    second = make_textured_nature_like_fixture(folder / "rain_on_ferns.jpg", seed=91)
    with Image.open(second) as image:
        ImageOps.invert(image.convert("RGB")).save(second)
    shutil.copyfile(first, folder / "cedar_canopy_copy.jpg")
    researcher = ResearchAgent(settings, get_studio_config(), get_storage())

    with get_session_factory()() as db:
        recommendations = researcher.recommend_photos(
            db, "dark_forest", include_local=True, include_pexels=False, include_unsplash=False
        )
        assert len(recommendations) == 2
        assert [row.overall_score for row in recommendations] == sorted(
            [row.overall_score for row in recommendations], reverse=True
        )
        for recommendation in recommendations:
            assert recommendation.source_asset_id
            assert recommendation.analysis_json["scores"]["image_quality"] >= 0
            assert recommendation.analysis_json["scores"]["composition"] >= 0
            assert recommendation.analysis_json["scores"]["lighting"] >= 0
            assert recommendation.analysis_json["scores"]["realism"] >= 0
            assert recommendation.analysis_json["scores"]["subtle_video_suitability"] >= 0
            assert recommendation.explanation
            asset = db.get(SourceAsset, recommendation.source_asset_id)
            thumbnail_key = asset.metadata_json["thumbnail_storage_key"]
            assert get_storage().exists(thumbnail_key)

        rescanned = researcher.recommend_photos(
            db, "dark_forest", include_local=True, include_pexels=False, include_unsplash=False
        )
        assert len(rescanned) == 2
        assert db.query(PhotoRecommendation).filter_by(origin="local_folder").count() == 2
        assert db.query(SourceAsset).filter_by(origin="local_folder").count() == 2


def test_unsplash_discovery_keeps_photo_remote_until_user_selection(tmp_path: Path, monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "results": [{
                    "id": "nature-17",
                    "alt_description": "Quiet river through a forest",
                    "width": 2400,
                    "height": 3600,
                    "urls": {
                        "small": "https://images.unsplash.com/photo-small?ixid=one",
                        "raw": "https://images.unsplash.com/photo-original?ixid=one",
                    },
                    "links": {
                        "html": "https://unsplash.com/photos/nature-17",
                        "download_location": "https://api.unsplash.com/photos/nature-17/download?ixid=one",
                    },
                    "user": {
                        "name": "Nature Creator",
                        "links": {"html": "https://unsplash.com/@nature_creator"},
                    },
                }]
            }

    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, **_kwargs):
            calls.append(url)
            return Response()

    monkeypatch.setattr("app.providers.stock.unsplash.httpx.Client", Client)
    candidates = UnsplashPhotoProvider("test-key").discover(
        "dark_forest", "quiet river", download_dir=tmp_path
    )
    assert len(candidates) == 1
    assert candidates[0].local_path is None
    assert candidates[0].preview_url.startswith("https://images.unsplash.com/")
    assert candidates[0].download_location.startswith("https://api.unsplash.com/")
    assert candidates[0].creator_url == "https://unsplash.com/@nature_creator"
    assert calls == ["https://api.unsplash.com/search/photos"]
    assert list(tmp_path.iterdir()) == []


def test_unsplash_download_event_and_source_import_happen_after_selection(isolated_env: Path, monkeypatch):
    settings = get_settings()
    settings.unsplash_access_key = "test-key"
    storage = get_storage()
    researcher = ResearchAgent(settings, get_studio_config(), storage)
    photo_path = make_textured_nature_like_fixture(isolated_env / "unsplash-photo.jpg", seed=301)
    photo_bytes = photo_path.read_bytes()
    calls = []

    class Response:
        headers = {"content-type": "image/jpeg"}
        content = photo_bytes

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, **_kwargs):
            calls.append(url)
            return Response()

    monkeypatch.setattr("app.agents.research_agent.httpx.Client", Client)
    with get_session_factory()() as db:
        recommendation = PhotoRecommendation(
            origin="unsplash",
            external_id="nature-301",
            category="dark_forest",
            title="Forest creek",
            source_url="https://unsplash.com/photos/nature-301",
            photographer="Nature Creator",
            creator_url="https://unsplash.com/@nature_creator",
            license_name="Unsplash License",
            license_url="https://unsplash.com/license",
            usage_permitted=True,
            attribution_required=True,
            attribution_text="Photo by Nature Creator on Unsplash",
            preview_url="https://images.unsplash.com/photo-small?ixid=301",
            image_url="https://images.unsplash.com/photo-original?ixid=301",
            download_location="https://api.unsplash.com/photos/nature-301/download?ixid=301",
            width=1080,
            height=1920,
            analysis_json={},
            overall_score=80.0,
            explanation="Balanced composition and soft lighting.",
        )
        db.add(recommendation)
        db.commit()
        asset = researcher.materialize_recommendation(db, recommendation.id)
        assert asset.origin == "unsplash"
        assert asset.usage_permitted is True
        assert asset.attribution_required is True
        assert recommendation.source_asset_id == asset.id
        assert storage.exists(asset.metadata_json["thumbnail_storage_key"])

    assert calls == [
        "https://api.unsplash.com/photos/nature-301/download?ixid=301",
        "https://images.unsplash.com/photo-original?ixid=301",
    ]
