import sys
from pathlib import Path

# Import the package from the source tree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import pytest  # noqa: E402

from asl_web_ui import servers  # noqa: E402


@pytest.fixture(autouse=True)
def _app_rpt_before_dual_stack(monkeypatch):
    """New registrations and statpost_url go where this app_rpt version points
    them (asl_web_ui.servers); tests assume one before 3.11 unless they say."""
    monkeypatch.setattr(servers, "installed_app_rpt", lambda: (3, 10, 8))
