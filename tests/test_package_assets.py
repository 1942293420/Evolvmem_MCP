"""Build an isolated wheel: served static files must survive installation."""
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile


def test_wheel_includes_nested_redesign_page(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = tmp_path / 'source'
    source.mkdir()
    for name in ('pyproject.toml', 'README.md', 'THIRD_PARTY_NOTICES.md'):
        shutil.copy2(root / name, source / name)
    shutil.copytree(root / 'LICENSES', source / 'LICENSES')
    package = source / 'evolvmem'
    package.mkdir()
    shutil.copy2(root / 'evolvmem' / '__init__.py', package / '__init__.py')
    shutil.copytree(root / 'evolvmem' / 'web_static', package / 'web_static')
    result = subprocess.run([sys.executable, '-c',
                             "from setuptools.build_meta import build_wheel; build_wheel('dist')"],
                            cwd=source, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    wheel = next((source / 'dist').glob('*.whl'))
    asset = 'evolvmem/web_static/redesign/index.html'
    with zipfile.ZipFile(wheel) as built:
        assert asset in built.namelist(), '/redesign must work in installed distributions'
        assert built.read(asset) == (root / asset).read_bytes()

        asset_v2 = "evolvmem/web_static/v2/js/live-views.js"
        assert asset_v2 in built.namelist(), "production fact views must be packaged"
        assert built.read(asset_v2) == (root / asset_v2).read_bytes()

        gates = "evolvmem/web_static/v2/js/review-gates.js"
        assert built.read(gates) == (root / gates).read_bytes()

        picker = "evolvmem/web_static/v2/js/history-project-picker.js"
        assert picker in built.namelist()
        assert built.read(picker) == (root / picker).read_bytes()

        times = "evolvmem/web_static/v2/js/history-time.js"
        assert times in built.namelist()
        assert built.read(times) == (root / times).read_bytes()

        content = "evolvmem/web_static/v2/js/history-content.js"
        assert content in built.namelist()
        assert built.read(content) == (root / content).read_bytes()

        for calendar_asset in ('evolvmem/web_static/v2/js/history-date-filter.js', 'evolvmem/web_static/v2/styles/history-date-filter.css'):
            assert calendar_asset in built.namelist(), 'history calendar must work from an installed wheel'
            assert built.read(calendar_asset) == (root / calendar_asset).read_bytes()
