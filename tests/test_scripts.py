"""The scripts beside the product: they write to databases of their own only."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import POSTGRES
from fresh import beside, is_new, new_database
from helpers import Person, access, state

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def run(where: str, *command, **more) -> tuple[int, str]:
    env = {**os.environ, "MEMDEPOT_DATABASE": where, "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]]), **more}
    done = subprocess.run([sys.executable, *map(str, command)], env=env, capture_output=True, text=True, timeout=100)
    return done.returncode, done.stdout + done.stderr


@pytest.mark.slow
@pytest.mark.parametrize("script", ["bench_memory", "bench_saves", "bench_store", "check_install"])
def test_a_script_leaves_the_database_of_the_person_alone(db, tmp_path, script):
    """MEMDEPOT_DATABASE names a store with one memory in it, of the very person a server would work for."""
    store = db.open()
    me = store.maintenance.person()
    Person(store, access(me)).save("only here")
    before = state(store)
    folder = tmp_path / "work"
    folder.mkdir()
    if script == "bench_memory":            # as far as the first question; the rest needs the models
        code, out = run(db.where, "-c", f"import sys; sys.path[:0] = [{str(SCRIPTS)!r}]; import bench_memory as b\n"
                        "class Over(Exception): pass\ndef client(home, *a, **k): raise Over(home.database)\nb.Client = client\nb.main('nowhere', '20')", TMPDIR=str(folder))
        assert code == 1 and "Over: " in out and str(folder) in out.splitlines()[-1], out
    elif script == "bench_saves":
        code, out = run(db.where, SCRIPTS / "bench_saves.py", "--disk", "memory", "--folder", folder, "--seconds", "1", "--clients", "2")
        found = json.loads(out.splitlines()[-1])           # how fast it was says nothing here: this folder is not in memory, and a disk may stand still
        assert found["saves"] and found["missing"] == 0 and found["store"] == "sqlite" and code == (0 if found["passed"] else 1), out
    elif script == "bench_store":
        code, out = run(db.where, SCRIPTS / "bench_store.py", "sqlite", folder, FACTS="300")
        assert code == 0 and json.loads(out)["facts"] == 300, out
    else:
        for step in ("first", "second"):
            code, out = run(db.where, SCRIPTS / "check_install.py", step, folder / "home", HOME=str(tmp_path / "nobody"), USERPROFILE=str(tmp_path / "nobody"))
            assert code == 0 and not (tmp_path / "nobody").exists(), out
        assert "is there already" in run(db.where, SCRIPTS / "check_install.py", "first", folder / "home")[1]
    assert state(store) == before


# ------------------------------------------------------------------ databases that are made for a test or a measurement
@pytest.mark.parametrize("admin", ["postgresql://u:" + "p%2Fw@h:5433/postgres?options=-c%20search_path%3D/a/b", "postgresql:///postgres?host=/run/pg&port=5433",
                                   "postgresql://h/postgres?sslrootcert=/etc/ca.pem", "host=/run/pg dbname=postgres application_name='a/b c'", "postgresql://h1,h2/postgres"])
def test_another_database_on_the_same_server(admin):
    """Whatever the address holds, only the name of the database is another one."""
    read = pytest.importorskip("psycopg.conninfo").conninfo_to_dict
    where = beside(admin, "new_1")
    assert where.startswith("postgresql://") and read(where) == {**read(admin), "dbname": "new_1"}


def test_a_slash_in_the_address_does_not_lead_to_the_old_database(db, tmp_path):
    """The database of the person, named with an option that has a slash in it."""
    if db.kind == "sqlite":
        pytest.skip("addresses")
    store = db.open()
    Person(store, access(store.maintenance.person())).save("only here")
    before = state(store)
    admin = db.where + ("&" if "?" in db.where else "?") + "application_name=a/b"
    with new_database(admin) as where:
        import psycopg
        with psycopg.connect(where) as new, psycopg.connect(admin) as old:
            assert new.info.dbname != old.info.dbname and new.info.parameter_status("application_name") == "a/b"
    with pytest.raises(SystemExit):                       # it is called what it should be, but is not empty
        is_new(admin, db._name())
    with pytest.raises(SystemExit):
        is_new(POSTGRES, "new_1")
    code, out = run(db.where, "-c", f"import sys; sys.path[:0] = [{str(SCRIPTS)!r}]; from own import new_home\nwith new_home({str(tmp_path)!r}, {admin!r}) as h: print(h.database)")
    assert code == 0 and db._name() not in out, out
    assert state(store) == before
