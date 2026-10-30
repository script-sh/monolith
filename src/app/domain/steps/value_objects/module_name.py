from enum import StrEnum


class ModuleName(StrEnum):
    """The modules table is seeded from exactly these members, and an integration test
    asserts the two agree - adding a member without a migration is a deployment defect."""

    PACKAGE = "package"
    DIRECTORY = "directory"
    COMMAND = "command"
    RAW_SHELL = "raw_shell"
    FILE = "file"
    LINE_IN_FILE = "line_in_file"
    SERVICE = "service"
    USER = "user"
    DOWNLOAD = "download"
    SYSCTL = "sysctl"
    GROUP = "group"
    ASSERT = "assert"
    CRON = "cron"
    TEMPLATE = "template"
