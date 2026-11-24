import pytest

from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.tenancy import NoTenantError, current_tenant, require_tenant, tenant_scope


def test_scope_sets_and_restores_tenant() -> None:
    outer, inner = TenantId.new(), TenantId.new()
    assert current_tenant() is None
    with tenant_scope(outer):
        assert require_tenant() == outer
        with tenant_scope(inner):
            assert current_tenant() == inner
        assert current_tenant() == outer
    assert current_tenant() is None


def test_scope_restored_after_exception() -> None:
    with pytest.raises(RuntimeError), tenant_scope(TenantId.new()):
        raise RuntimeError
    assert current_tenant() is None


def test_require_tenant_outside_scope() -> None:
    with pytest.raises(NoTenantError):
        require_tenant()


def test_scope_requires_tenant_id() -> None:
    with pytest.raises(TypeError), tenant_scope(DocumentId.new()):  # type: ignore[arg-type]
        pass
