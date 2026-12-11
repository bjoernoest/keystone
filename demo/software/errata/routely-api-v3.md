# Routely 3.0 migration note

Routely 3.0 removes `request.path_params`. Handlers must read path parameters
from `request.scope["path_params"]` instead. The mapping is no longer attached
to the request object, and accessing `request.path_params` raises AttributeError.
The 2.x line is deprecated; new projects must target 3.0.
