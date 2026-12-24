"""
The local dashboard: a web page for drafts, accounts, schedules and settings that is
served by this computer. Start it with "python src/cli.py dashboard".
"""
from web.server import DashboardError, run_dashboard

__all__ = ["DashboardError", "run_dashboard"]
