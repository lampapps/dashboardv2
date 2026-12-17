"""The console's tabs, in display order."""

from .agents import AgentsPane
from .database import DatabasePane
from .diagnostics import DiagnosticsPane
from .docs import DocsPane
from .files import FilesPane
from .service import ServicePane
from .status import StatusPane

PANES = [AgentsPane, StatusPane, FilesPane, DatabasePane, DiagnosticsPane, ServicePane, DocsPane]
