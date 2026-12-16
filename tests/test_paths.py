from pathlib import Path

from scriptorium.paths import PathMapper


def test_identity_mapping_is_a_no_op():
    m = PathMapper("/data", "/data")
    assert m.to_local("/data/a.mp4") == Path("/data/a.mp4")


def test_maps_the_prefix():
    m = PathMapper("/data", "/media")
    assert m.to_local("/data/a.mp4") == Path("/media/a.mp4")


def test_only_matches_at_a_path_boundary():
    # A plain str.replace rewrote /mnt/data/a.mp4 to /mnt/media/a.mp4,
    # because "/data" occurs in the middle of it.
    m = PathMapper("/data", "/media")
    assert m.to_local("/mnt/data/a.mp4") == Path("/mnt/data/a.mp4")
    assert m.to_local("/database/a.mp4") == Path("/database/a.mp4")
    assert m.to_local("/data2/a.mp4") == Path("/data2/a.mp4")


def test_maps_the_bare_prefix():
    m = PathMapper("/data", "/media")
    assert m.to_local("/data") == Path("/media")


def test_trailing_slashes_are_tolerated():
    m = PathMapper("/data/", "/media/")
    assert m.to_local("/data/a.mp4") == Path("/media/a.mp4")


def test_nested_directories_are_preserved():
    m = PathMapper("/data", "/media")
    assert m.to_local("/data/x/y/z.mp4") == Path("/media/x/y/z.mp4")


def test_to_stash_is_the_inverse():
    m = PathMapper("/data", "/media")
    assert m.to_stash(Path("/media/x/a.mp4")) == "/data/x/a.mp4"
    assert m.to_stash("/media") == "/data"


def test_to_stash_leaves_uncovered_paths_alone():
    m = PathMapper("/data", "/media")
    assert m.to_stash("/elsewhere/a.mp4") == "/elsewhere/a.mp4"


def test_root_prefix_maps_every_absolute_path():
    # PATH_FROM=/ used to strip to "" and read as "no mapping", so nothing
    # was translated and the mount guard blamed the mount.
    m = PathMapper("/", "/media")
    assert m.to_local("/data/a.mp4") == Path("/media/data/a.mp4")
    assert m.to_local("/a.mp4") == Path("/media/a.mp4")


def test_root_as_path_to_strips_the_prefix():
    m = PathMapper("/data", "/")
    assert m.to_local("/data/a.mp4") == Path("/a.mp4")


def test_bare_prefix_under_root_path_to_is_root_not_dot():
    # Path("") is ".", which the worker would then open or scan.
    m = PathMapper("/data", "/")
    assert m.to_local("/data") == Path("/")


def test_to_stash_handles_root():
    m = PathMapper("/", "/media")
    assert m.to_stash(Path("/media/x/a.mp4")) == "/x/a.mp4"


def test_windows_stash_paths_are_mapped():
    # Stash on Windows reports backslashes; the container sees the mount.
    m = PathMapper("C:\\media", "/data")
    assert m.to_local("C:\\media\\x\\a.mp4") == Path("/data/x/a.mp4")
    assert m.to_local("C:\\media") == Path("/data")


def test_windows_prefix_with_forward_slashes_also_matches():
    m = PathMapper("C:/media", "/data")
    assert m.to_local("C:\\media\\a.mp4") == Path("/data/a.mp4")


def test_a_drive_letter_matches_whatever_its_case():
    # Windows reports the drive in either case, and a PATH_FROM typed in
    # the other one must still map.
    m = PathMapper("C:\\media", "/data")
    assert m.to_local("c:\\media\\x\\a.mp4") == Path("/data/x/a.mp4")
    assert m.to_local("C:\\media\\a.mp4") == Path("/data/a.mp4")
    m = PathMapper("c:\\media", "/data")
    assert m.to_local("C:\\media\\a.mp4") == Path("/data/a.mp4")


def test_a_drive_letter_is_not_a_prefix_of_a_longer_name():
    m = PathMapper("C:\\media", "/data")
    assert m.to_local("c:\\mediaX\\a.mp4") == Path("c:\\mediaX\\a.mp4")


def test_linux_backslash_is_not_a_separator():
    m = PathMapper("/data", "/media")
    assert m.to_local("/data/a\\b.mp4") == Path("/media/a\\b.mp4")


def test_stash_parent_of_windows_path_is_the_directory():
    # Path("C:\\media\\a.mp4").parent is "." on Linux, which was sent to
    # metadataScan.
    from scriptorium.paths import stash_parent
    assert stash_parent("C:\\media\\x\\a.mp4") == "C:\\media\\x"
    assert stash_parent("C:\\a.mp4") == "C:\\"


def test_stash_parent_of_posix_path():
    from scriptorium.paths import stash_parent
    assert stash_parent("/data/x/a.mp4") == "/data/x"
    assert stash_parent("/a.mp4") == "/"


def test_stash_parent_is_empty_without_a_directory():
    from scriptorium.paths import stash_parent
    assert stash_parent("a.mp4") == ""
    assert stash_parent("") == ""


def test_stash_library_parent_of_never_yields_dot():
    from scriptorium.library import StashLibrary
    scene = {"files": [{"path": "C:\\media\\a.mp4"}]}
    assert StashLibrary.parent_of(scene) == "C:\\media"
    assert StashLibrary.parent_of({"files": [{"path": "a.mp4"}]}) == ""
