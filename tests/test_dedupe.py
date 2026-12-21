"""Dedupe key and description hash helpers."""

from talent_radar.pipeline.dedupe import hash_description, make_dedupe_key, normalize_dedupe_part


def test_normalize_dedupe_part_strips_case_and_punctuation() -> None:
    assert normalize_dedupe_part("  New York, NY! ") == "new york ny"
    assert normalize_dedupe_part(None) == ""


def test_make_dedupe_key_joins_normalized_parts() -> None:
    assert (
        make_dedupe_key("Anthropic", "Applied AI Engineer, Commercial", "San Francisco, CA")
        == "anthropic|applied ai engineer commercial|san francisco ca"
    )


def test_hash_description_is_stable_sha256() -> None:
    digest = hash_description("Build APIs.")
    assert digest == hash_description("Build APIs.")
    assert digest != hash_description("Build APIs!")
    assert len(digest) == 64
