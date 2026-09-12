from enum import StrEnum


class ModuleName(StrEnum):
    """The modules table is seeded from exactly these members, and an integration test
    asserts the two agree - adding a member without a migration is a deployment defect."""

    PACKAGE = "package"
    DIRECTORY = "directory"
    COMMAND = "command"
    RAW_SHELL = "raw_shell"
