from src.app.domain.users.entities.user import User
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.onboarding_intent import OnboardingIntent
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.users.value_objects.username import Username
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel


def to_domain(model: UserModel) -> User:
    return User(
        id=UserId(model.id),
        email=Email(model.email),
        username=Username(model.username) if model.username else None,
        password_hash=PasswordHash(model.password_hash) if model.password_hash else None,
        email_verified_at=model.email_verified_at,
        username_claimed_at=model.username_claimed_at,
        created_at=model.created_at,
        updated_at=model.updated_at,
        deleted_at=model.deleted_at,
        onboarding_intent=(
            None if model.onboarding_intent is None else OnboardingIntent(model.onboarding_intent)
        ),
    )


def to_model(user: User) -> UserModel:
    return UserModel(
        # None lets Postgres assign the identity on insert.
        id=user.id.value if user.id else None,
        email=user.email.value,
        username=user.username.value if user.username else None,
        password_hash=user.password_hash.value if user.password_hash else None,
        email_verified_at=user.email_verified_at,
        username_claimed_at=user.username_claimed_at,
        confusable_skeleton=user.username.skeleton if user.username else None,
        created_at=user.created_at,
        updated_at=user.updated_at,
        deleted_at=user.deleted_at,
        onboarding_intent=(
            None if user.onboarding_intent is None else user.onboarding_intent.value
        ),
    )
