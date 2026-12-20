"""Isolated local fixture server: no dotenv, LLM, real commerce or user databases."""
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.core.conversation import ConversationManager
from evipick_agent.persona.flow import PersonaFlow
from evipick_agent.price.history import PriceHistoryStore
from evipick_agent.entrypoints.server import create_server
from evipick_agent.tools import build_mock_registry


def stop(_signum, _frame):
    # The parent also forwards SIGTERM after a terminal interrupt.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, stop)

with tempfile.TemporaryDirectory(prefix="evipick-frontend-demo-") as temp:
    db = str(Path(temp) / "prices.sqlite3")
    agent = EviPickAgent(build_mock_registry(monitor_db_path=db), data_source="mock_ebay")
    agent.price_history_store = PriceHistoryStore(db)
    manager = ConversationManager(agent)
    if os.environ.get("EVIPICK_PERSONA_MODE", "").strip().lower() in {"1", "true", "yes", "on"}:
        manager = PersonaFlow(manager)
    server = create_server(manager, port=0)
    print(json.dumps({"port": server.server_address[1]}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
