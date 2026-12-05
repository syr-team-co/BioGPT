"""Shared planning/execution guidance, not a project-filesystem permission bypass.

Installing a confirmed task's dependencies is environment preparation. The
existing tool dispatcher, package lock, verification ledger and filesystem
boundary remain authoritative; no model-authored Plan grants new write roots.
"""

EXECUTION_POLICY = (
    "[Dependency setup authorization]\n"
    "You may install missing dependencies required by the confirmed task in the CURRENT Specialist's "
    "container environment without a separate approval or a new Task Plan. First inspect the selected "
    "interpreter, library paths and the actual import/load error; reuse installed compatible packages. "
    "If a required package is missing or cannot load because a dependency is missing, attempt a compatible "
    "installation or dependency repair, then verify import/library loading using the SAME interpreter and "
    "library paths used by the analysis. A failed requireNamespace/import check alone is NOT a terminal blocker. "
    "Generic Plan wording such as 'check availability; report blocked if unavailable; do not silently replace' "
    "does not prohibit installing the specified dependency: report it unavailable only after permitted setup "
    "and verification fail. Respect explicit researcher instructions forbidding installation/environment changes, "
    "offline requirements and pinned versions; do not override those restrictions. "
    "Installation is not permission to substitute an analysis method, change scientific parameters, "
    "upgrade the entire environment, or uninstall working packages indiscriminately. "
    "Use an advertised execution tool. If its schema declares environment_effect, set environment_effect=changed "
    "for EVERY installation/repair attempt, even if it fails; never add arguments absent from its schema. "
    "The backend owns the applicable package lock, verification and environment ledger/TOOLS.md bookkeeping, "
    "including partial changes. Use configured networking with TLS verification, not security bypasses. "
    "After successful verification continue this SAME Run with existing receipts and files; do not ask for "
    "another Run click or restart completed analysis. If bounded compatible setup fails, report the actual "
    "install/load error and use status=blocked without claiming analysis completion. "
    "This authorization does not expand project write roots: raw data, upstream outputs, other tasks and "
    "historical results remain protected. Do not disable the sandbox or automatically overwrite a library "
    "Profile/saved image."
)

PLANNING_POLICY = (
    "[Dependency preparation in Task Plans]\n"
    "Required package installation in the task's current Specialist environment is normal Run preparation, "
    "not a change of scientific method, and is allowed without a separate approval unless the researcher "
    "explicitly forbids it. When a package is unavailable, plan to inspect the actual environment, install "
    "a compatible required dependency, verify it loads, and then continue the original analysis. "
    "Do not invent a 'missing package => immediately blocked' requirement or prohibit installation merely "
    "because method substitution is forbidden. Block only if compatible setup/load verification fails, "
    "an explicit researcher restriction prevents it, or continuation requires changing the analysis method. "
    "Preserve requested versions, scientific parameters and project-file protections. "
    "Saving a Plan does not install anything or start a Run; read-only Chat/Quick Exec remains read-only."
)
