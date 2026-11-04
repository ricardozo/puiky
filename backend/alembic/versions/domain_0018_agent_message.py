"""dominio: memoria del agente (agent_message)

Cadena de DOMINIO. Se aplica por cada inquilino:
    alembic -x tenant=t_<slug> upgrade domain@head

Guarda cada conversación con el agente (texto del usuario, herramientas
llamadas con sus resultados y respuesta final), para que la memoria sobreviva
a reinicios y el modelo sepa qué hizo de verdad en los turnos anteriores.

Revision ID: domain_0018
Revises: domain_0017
Create Date: 2026-11-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "domain_0018"
down_revision: str | None = "domain_0017"
branch_labels: Sequence[str] | None = None
depends_on: str | None = None


def upgrade() -> None:
    # IF NOT EXISTS: en inquilinos recién aprovisionados el baseline ya la crea.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_message (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            conversacion VARCHAR(120) NOT NULL,
            turno UUID NOT NULL,
            rol VARCHAR(20) NOT NULL,
            contenido JSONB NOT NULL,
            creado TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_message_conv_creado "
        "ON agent_message (conversacion, creado)"
    )


def downgrade() -> None:
    op.drop_table("agent_message")
