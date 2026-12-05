"""BioLab worker services.

Keep package import side-effect free. Callers import concrete submodules or
symbols directly; task-runner health checks must not initialize Chroma memory
or Docker runtime state merely by importing this package.
"""
