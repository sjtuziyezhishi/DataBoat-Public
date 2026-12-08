import fnmatch
from pathlib import Path

def test_build_manifest_covers_required_runtime_prompt():
    import setuptools.config.pyprojecttoml as config
    root = Path(__file__).resolve().parents[2]
    metadata = config.read_configuration(str(root / 'pyproject.toml'), expand=False)
    patterns = metadata['tool']['setuptools']['package-data']['report_agent']
    assert any(fnmatch.fnmatch('prompts/benchmark_migration.txt', pattern) for pattern in patterns)
