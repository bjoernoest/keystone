# Routely 2.x routing API

Routely handlers receive a request object. Path parameters declared in the
route pattern are available as a mapping on `request.path_params`, for example
`request.path_params["account_id"]`. Values are strings and must be converted
by the handler. This API is stable for every 2.x release.
