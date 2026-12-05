"""Unit tests of the proposed database authorization policy."""

from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from app.auth import require_engagement_assignment
from app.db import SessionLocal
from app.errors import ApiError
from app.models import Client, Engagement, UserEngagementRole, UserSystemRole


def test_active_assignment_and_revocation(api):
    with SessionLocal() as db:
        client = Client(name="Synthetic client", tax_id="0101234567")
        db.add(client)
        db.flush()
        db.add(Engagement(client_id=client.id, code="E1"))
        db.flush()
        grant = UserEngagementRole(
            user_id="test-principal", client_id=client.id, engagement_id="E1",
            role="reviewer", granted_by="test-administrator",
        )
        db.add(grant)
        db.flush()
        require_engagement_assignment(db, grant.user_id, client.id, "E1")
        grant.revoked_at = datetime.now(timezone.utc)
        db.flush()
        with pytest.raises(ApiError) as error:
            require_engagement_assignment(db, grant.user_id, client.id, "E1")
        assert error.value.code == "not_found"

        new_grant = UserEngagementRole(
            user_id=grant.user_id,
            client_id=client.id,
            engagement_id="E1",
            role="reviewer",
            granted_by="test-administrator",
        )
        db.add(new_grant)
        db.flush()

        require_engagement_assignment(db, grant.user_id, client.id, "E1")
        db.refresh(grant)
        db.refresh(new_grant)
        assert grant.revoked_at is not None
        assert new_grant.revoked_at is None

def test_system_admin_is_separate_from_engagement_assignment(api):
    with SessionLocal() as db:
        client = Client(name="Synthetic client", tax_id="0101234567")
        db.add(client)
        db.flush()
        db.add(Engagement(client_id=client.id, code="E1"))
        db.add(UserSystemRole(user_id="admin", role="administrator", granted_by="test"))
        db.flush()

        with pytest.raises(ApiError) as error:
            require_engagement_assignment(db, "admin", client.id, "E1")
        assert error.value.code == "not_found"

        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(UserEngagementRole(
                    user_id="admin", client_id=client.id, engagement_id="E1",
                    role="administrator", granted_by="test",
                ))
                db.flush()

        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(UserSystemRole(user_id="reviewer", role="reviewer", granted_by="test"))
                db.flush()
