from datetime import datetime
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base


class Empresa(Base):
    __tablename__ = "empresas"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    nome: Mapped[str] = mapped_column(String(150), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    evolution_instance: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)

    prompt_sistema: Mapped[str] = mapped_column(Text, nullable=False)

    # Transbordo e comportamento do bot
    destino_equipe: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    pausar_apos_transbordo: Mapped[bool] = mapped_column(Boolean, default=True)
    pausa_humana_horas: Mapped[int] = mapped_column(Integer, default=48)
    debounce_segundos: Mapped[int] = mapped_column(Integer, default=8)

    # Controle de horário de funcionamento (espelhando seu .env atual)
    horario_ativo: Mapped[bool] = mapped_column(Boolean, default=False)
    fuso_horario: Mapped[str] = mapped_column(String(50), default="America/Sao_Paulo")
    modo_fora_horario: Mapped[str] = mapped_column(String(40), default="atender_com_aviso")
    horario_semana: Mapped[Optional[str]] = mapped_column(String(20), default="08:00-18:00", nullable=True)
    horario_sabado: Mapped[Optional[str]] = mapped_column(String(20), default="08:00-12:00", nullable=True)
    horario_domingo: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    descricao_horario: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    cooldown_aviso_fechado_horas: Mapped[int] = mapped_column(Integer, default=6)

    # Modo teste e limites do plano
    modo_teste: Mapped[bool] = mapped_column(Boolean, default=False)
    numeros_teste: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    limite_mensagens_mes: Mapped[int] = mapped_column(Integer, default=1000)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)

    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    usuarios: Mapped[List["Usuario"]] = relationship(back_populates="empresa", cascade="all, delete-orphan")
    documentos: Mapped[List["Documento"]] = relationship(back_populates="empresa", cascade="all, delete-orphan")
    atendimentos: Mapped[List["Atendimento"]] = relationship(back_populates="empresa", cascade="all, delete-orphan")
    consumos: Mapped[List["ConsumoToken"]] = relationship(back_populates="empresa", cascade="all, delete-orphan")


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    empresa_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("empresas.id", ondelete="CASCADE"),
        nullable=True,  # None para superadmin
        index=True,
    )
    nome: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(150), unique=True, index=True, nullable=False)
    senha_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    papel: Mapped[str] = mapped_column(String(20), default="cliente", nullable=False)  # superadmin | cliente
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    empresa: Mapped[Optional["Empresa"]] = relationship(back_populates="usuarios")


class Documento(Base):
    __tablename__ = "documentos"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    empresa_id: Mapped[int] = mapped_column(
        ForeignKey("empresas.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    nome_arquivo: Mapped[str] = mapped_column(String(255), nullable=False)
    caminho_arquivo: Mapped[str] = mapped_column(String(500), nullable=False)
    total_chunks: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(30), default="ativo", nullable=False)  # indexando | ativo | erro
    enviado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    empresa: Mapped["Empresa"] = relationship(back_populates="documentos")


class Atendimento(Base):
    __tablename__ = "atendimentos"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    empresa_id: Mapped[int] = mapped_column(
        ForeignKey("empresas.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    telefone_cliente: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
    nome_cliente: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    resumo_transbordo: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="bot", nullable=False)  # bot | aguardando_humano | finalizado
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    empresa: Mapped["Empresa"] = relationship(back_populates="atendimentos")


class ConsumoToken(Base):
    __tablename__ = "consumo_tokens"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    empresa_id: Mapped[int] = mapped_column(
        ForeignKey("empresas.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    modelo: Mapped[str] = mapped_column(String(100), nullable=False)
    tokens_entrada: Mapped[int] = mapped_column(Integer, default=0)
    tokens_saida: Mapped[int] = mapped_column(Integer, default=0)
    custo_estimado_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=Decimal("0.000000"))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    empresa: Mapped["Empresa"] = relationship(back_populates="consumos")