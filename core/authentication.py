from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication


class CompanyJWTAuthentication(JWTAuthentication):
    """Stops a signed-in session as soon as the person's last company ends their employment."""

    def get_user(self, validated_token):
        from users.api.v1.services import UserService

        user = super().get_user(validated_token)
        if UserService.company_access_has_ended(user):
            raise AuthenticationFailed('Your access to this company has ended.', code='company_access_ended')
        return user
