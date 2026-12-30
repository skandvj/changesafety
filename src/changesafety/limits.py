"""Finite input limits. They are part of every digest; bump `version` on change."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    version: str = "limits/v2"
    max_ref_length: int = 256
    max_tree_entries: int = 100_000
    max_path_bytes: int = 4096
    max_source_bytes: int = 1_000_000
    max_total_source_bytes: int = 100_000_000
    max_sniff_file_bytes: int = 65_536
    max_sniff_total_bytes: int = 8_000_000
    max_manifest_bytes: int = 256_000
    max_yaml_depth: int = 16
    max_manifest_items: int = 5_000
    max_pattern_length: int = 512
    max_condition_chars: int = 120
    max_git_output_bytes: int = 256_000_000
    git_timeout_seconds: int = 60


DEFAULT_LIMITS = Limits()
