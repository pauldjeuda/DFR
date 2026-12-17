"""Le point d'entrée `dfr-web` doit réellement passer ses options à gunicorn (régression : `run([...])` plantait sous systemd)."""
import sys
import types

import pytest

from dfr import webserver


def _fake_gunicorn(monkeypatch, seen):
    def run(*args):  # même signature que gunicorn.app.wsgiapp.run : aucun argument
        assert not args, "run() de gunicorn ne prend aucun argument"
        seen["argv"] = list(sys.argv)

    module = types.ModuleType("gunicorn.app.wsgiapp")
    module.run = run
    monkeypatch.setitem(sys.modules, "gunicorn", types.ModuleType("gunicorn"))
    monkeypatch.setitem(sys.modules, "gunicorn.app", types.ModuleType("gunicorn.app"))
    monkeypatch.setitem(sys.modules, "gunicorn.app.wsgiapp", module)


def _conf(tmp_path, bind):
    path = tmp_path / "dfr.conf"
    path.write_text(f"""[node]
id = web-test
root = {tmp_path / 'data'}
state_db = {tmp_path / 'state' / 'state.db'}
[sync]
[peers]
[tls]
cert = {tmp_path / 'tls' / 'node.crt'}
key = {tmp_path / 'tls' / 'node.key'}
peers_dir = {tmp_path / 'tls' / 'peers'}
[logging]
file = {tmp_path / 'dfr.log'}
[web]
bind = {bind}
socket = {tmp_path / 'dfr.sock'}
""", encoding="utf-8")
    return path


def test_dfr_web_passes_its_options_through_argv(tmp_path, monkeypatch):
    conf = _conf(tmp_path, "127.0.0.1:8765")
    seen = {}
    _fake_gunicorn(monkeypatch, seen)
    monkeypatch.setattr(sys, "argv", ["dfr-web", "--config", str(conf)])
    webserver.main()
    assert seen["argv"][-3:] == ["--bind", "127.0.0.1:8765", "dfr.web:create_app()"]


def test_dfr_web_refuses_a_network_listener(tmp_path, monkeypatch):
    conf = _conf(tmp_path, "0.0.0.0:8765")
    monkeypatch.setattr(sys, "argv", ["dfr-web", "--config", str(conf)])
    with pytest.raises(SystemExit):
        webserver.main()
