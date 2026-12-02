"""설정 OIDC 시험의 `ALLOW_SOCIAL_LOGIN` 훅 — 시험 모듈과 따로 둬서 한 모듈 사본만 남게 한다."""

from django.contrib.auth.models import AbstractBaseUser, User

from sandcorp_kit.auth.social import SocialProfile

seen: list[SocialProfile] = []


def allow_kim(profile: SocialProfile) -> bool:
    seen.append(profile)
    return profile.sub == "u-kim"


def allow_broken(profile: SocialProfile) -> bool:
    raise RuntimeError("앱 훅이 터졌다")


def allow_truthy(profile: SocialProfile) -> bool:
    return "yes"  # type: ignore[return-value]  # True 가 아닌 값은 거부


def allow_director(profile: SocialProfile) -> bool:
    return profile.issuer == "https://idp.example.test" and profile.sub == "u-director"


def allow_all(profile: SocialProfile) -> bool:
    return True


def first_login(profile: SocialProfile) -> AbstractBaseUser:
    return User.objects.create_user(f"{profile.provider}-{profile.sub}", "")
