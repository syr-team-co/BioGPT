"""Task Plan inputs identify paths, not prose descriptions of upstream work."""
import re


INPUT_PATH_DESCRIPTION = (
    "Concrete file or directory paths, one path per item. Use project-relative paths "
    "(outputs/T024_.../objects/result.rds), or /workspace/project_data/... . "
    "For a root-level directory use ./directory. Query HiRes task/artifact details or list files "
    "to obtain exact paths first; never guess a folder name or write descriptions such as "
    "'T024 results'. Use [] only when no file input is needed. Data dependencies are resolved "
    "from these paths, not task names in prose."
)


def normalize_input_paths(values):
    """Syntactic boundary only; existence/availability is checked before execution.

    Plans may refer to registered future outputs, so a disk-exists check here would
    prevent planning downstream tasks. Historical artifact IDs remain compatible.
    """
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError("Plan inputs must be a list of file or directory paths")
    result = []
    for value in values:
        path = value.strip().strip('`').replace('\\', '/')
        legacy_artifact = re.fullmatch(r'artifact://[A-Za-z0-9_-]+', path)
        explicit_path = (
            path == '.' or path.startswith(('/', './'))
            or re.match(r'^[A-Za-z]:/', path)
            or re.match(r'^[^\s/:]+/', path)
            or re.fullmatch(r'[^/]+\.[A-Za-z0-9][A-Za-z0-9._-]{0,15}', path)
        )
        if (not path or len(path) > 4096 or any(c in path for c in '\n\r\x00*?[]')
                or '..' in path.split('/') or '://' in path and not legacy_artifact
                or not (explicit_path or legacy_artifact)):
            raise ValueError(
                f"Invalid input path: {value!r}. Supply an exact file/folder path, not a task "
                "number, description, URL or glob. Query HiRes task/artifact details or list files "
                "to find the path, then resubmit this same plan; no plan has been saved."
            )
        if path not in result:
            result.append(path)
    return result
