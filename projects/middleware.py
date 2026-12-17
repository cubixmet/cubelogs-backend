from channels.db import database_sync_to_async

JWT_SUBPROTOCOL = 'cubelogs.jwt'


@database_sync_to_async
def _user_from_token(raw_token):
    from rest_framework.exceptions import APIException
    from rest_framework_simplejwt.exceptions import TokenError
    from core.authentication import CompanyJWTAuthentication

    auth = CompanyJWTAuthentication()
    try:
        return auth.get_user(auth.get_validated_token(raw_token.encode()))
    except (APIException, TokenError):
        return None


class JWTWebSocketMiddleware:
    """
    Signs in WebSocket connections with the app's access token.
    Browsers cannot set headers on a WebSocket, so the app offers the subprotocols
    ['cubelogs.jwt', <token>]. That keeps the token out of URLs and access logs.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        offered = scope.get('subprotocols') or []
        if len(offered) == 2 and offered[0] == JWT_SUBPROTOCOL:
            user = await _user_from_token(offered[1])
            if user is not None:
                scope = {**scope, 'user': user}
        return await self.app(scope, receive, send)
