"""Files that nobody else may open: on Windows by a list. What decides about a list is tested on every system."""
from __future__ import annotations

import os
import stat
import subprocess

import pytest

from memdepot import acl, files
from memdepot.home import Home

ME = "S-1-5-21-1-2-3-1001"
OTHER = "S-1-5-21-1-2-3-1002"


@pytest.mark.parametrize("sddl,who", [
    (f"O:{ME}{acl.only(ME, True)}", []),
    (f"O:{ME}{acl.only(ME, False)}", []),
    (f"O:{ME}D:AI(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;FA;;;{ME})", []),             # a folder in the profile of a user, as Windows makes it
    (f"O:BAD:P(A;;FA;;;{ME})", []),
    (f"O:{ME}D:(A;;FA;;;{ME})(D;;FA;;;{OTHER})(A;;;;;WD)", []),                             # denied, or allowed nothing
    (f"O:{ME}D:AI(A;ID;FA;;;{ME})(A;ID;0x1200a9;;;BU)", ["BU"]),                              # all users may read
    (f"O:{ME}D:(A;OICIIO;FA;;;{OTHER})", [OTHER]),                                            # only what will be made in it
    (f"O:{ME}D:(XA;;FR;;;AU;(@User.x==\"a\"))(A;;FA;;;{ME})", ["AU"]),
    (f"O:{OTHER}D:(A;;FA;;;{ME})", [OTHER]),                                                  # who owns it can change the list
    (f"O:{ME}", ["everybody"]), (f"O:{ME}D:NO_ACCESS_CONTROL", ["everybody"]),
    (f"O:{ME}D:(A;;FA;;;{ME})(what is this)", ["somebody"]),
    (f"O:{ME}D:P", []),                                                                       # nobody at all
])
def test_who_is_let_in(sddl, who):
    assert acl.strangers(sddl, {ME}) == who


windows_only = pytest.mark.skipif(files.POSIX, reason="Windows")


@pytest.fixture
def made(monkeypatch):
    """What our files have at the very moment they are there."""
    seen = {}
    real = acl.windows()

    class Watched:
        sid, mine, read = real.sid, real.mine, staticmethod(real.read)

        @staticmethod
        def make(path, folder):
            real.make(path, folder)
            seen[path.name] = real.read(path)
    monkeypatch.setattr(acl, "windows", lambda: Watched)
    return seen


@windows_only
def test_windows_every_file_is_private_from_the_first_moment(tmp_path, made):
    open_to_all = tmp_path / "open"
    open_to_all.mkdir()
    subprocess.run(["icacls", str(open_to_all), "/grant", "*S-1-5-32-545:(OI)(CI)F"], check=True, capture_output=True)       # all users
    assert acl.strangers(acl.windows().read(open_to_all), acl.windows().mine)
    home = Home(open_to_all / "above/home")
    home.key(make=True)
    with home.lock():
        pass
    files.append_lines(home.folder / "lines", [[1]])
    (home.folder / "from-sqlite").write_text("takes over the list of its folder")
    assert {"above", "home", "lines"} <= set(made) and any(n.startswith("memory.db.server.key") for n in made)
    for name, sddl in made.items():
        assert acl.strangers(sddl, acl.windows().mine) == [], name
    for path in [home.folder, *home.folder.iterdir()]:
        assert acl.strangers(acl.windows().read(path), acl.windows().mine) == [], path
    home.check()


@windows_only
def test_windows_a_folder_that_others_can_open_is_refused(tmp_path):
    home = Home(tmp_path / "home")
    home.check()
    subprocess.run(["icacls", str(home.folder), "/grant", "*S-1-1-0:(OI)(CI)R"], check=True, capture_output=True)            # everyone may read
    with pytest.raises(PermissionError, match="other users can open it"):
        home.check()


@pytest.mark.skipif(not files.POSIX, reason="file modes")
def test_every_file_is_private_from_the_first_moment(tmp_path):
    was = os.umask(0)
    try:
        home = Home(tmp_path / "above/home")
        home.key(make=True)
        with home.lock():
            pass
        files.append_lines(home.folder / "lines", [[1]])
    finally:
        os.umask(was)
    assert {stat.S_IMODE(p.stat().st_mode) for p in home.folder.iterdir()} == {0o600}
    assert [stat.S_IMODE(p.stat().st_mode) for p in (home.folder, home.folder.parent)] == [0o700, 0o700]


def test_a_file_that_is_there_is_not_made_again(tmp_path):
    path = tmp_path / "one"
    os.close(files.open_private(path, os.O_RDWR | os.O_CREAT | os.O_EXCL))
    path.write_text("kept")
    os.close(files.open_private(path, os.O_RDWR | os.O_CREAT))
    assert path.read_text() == "kept"
    with pytest.raises(FileExistsError):
        files.open_private(path, os.O_RDWR | os.O_CREAT | os.O_EXCL)
