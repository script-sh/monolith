from enum import StrEnum


class OsTarget(StrEnum):
    """Frozen into a version at mint time. The value on the playbook is only the default for
    the next mint, so moving a playbook from Ubuntu to Alpine is legitimate and leaves every
    existing version compiling for what it was minted against."""

    UBUNTU = "ubuntu"
    DEBIAN = "debian"
    ALPINE = "alpine"


class Visibility(StrEnum):
    """Exists because the column does, and the column exists because the purge job partitions
    on it. Nothing in this slice reads it from a request or writes it to a response; the API
    surface and the transition that can set PRIVATE arrive with the pull endpoint."""

    PUBLIC = "public"
    PRIVATE = "private"
