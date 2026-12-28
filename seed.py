import os
from pathlib import Path

import bcrypt
from dotenv import load_dotenv

from database import Base, SessionLocal, engine, redis_client
from models import Empresa, Usuario

load_dotenv()


def env_bool(nome: str, padrao: bool = False) -> bool:
    valor = os.getenv(nome)
    if valor is None:
        return padrao
    return valor.strip().lower() in {"1", "true", "sim", "yes", "on"}


def env_int(nome: str, padrao: int) -> int:
    valor = os.getenv(nome, "").strip()
    return int(valor) if valor.isdigit() else padrao


def gerar_hash_senha(senha: str) -> str:
    return bcrypt.hashpw(senha.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def carregar_prompt_inicial() -> str:
    caminho_prompt = Path("dados/prompt.txt")
    if caminho_prompt.exists():
        conteudo = caminho_prompt.read_text(encoding="utf-8").strip()
        if conteudo:
            return conteudo

    try:
        from motor import SYSTEM_PROMPT_PADRAO
        return SYSTEM_PROMPT_PADRAO
    except Exception:
        return "Você é um atendente humano no WhatsApp, simpático, direto e objetivo."


def inicializar_banco() -> None:
    print("1. Testando conexão com Redis...")
    assert redis_client.ping(), "Redis não respondeu ao ping."
    print("   Redis OK.")

    print("2. Criando tabelas no PostgreSQL...")
    Base.metadata.create_all(bind=engine)
    print("   Tabelas verificadas/criadas com sucesso.")

    db = SessionLocal()
    try:
        slug_padrao = "toldos-ermelinda"
        empresa = db.query(Empresa).filter(Empresa.slug == slug_padrao).first()

        if not empresa:
            numeros_teste = os.getenv("NUMEROS_TESTE", "").strip()
            empresa = Empresa(
                nome="Toldos e Telhados Ermelinda",
                slug=slug_padrao,
                evolution_instance=os.getenv("EVOLUTION_INSTANCE", "agente-rag").strip(),
                prompt_sistema=carregar_prompt_inicial(),
                destino_equipe=os.getenv("DESTINO_EQUIPE", "").strip() or None,
                pausar_apos_transbordo=env_bool("PAUSAR_APOS_TRANSBORDO", True),
                pausa_humana_horas=env_int("PAUSA_HUMANA_HORAS", 48),
                debounce_segundos=env_int("DEBOUNCE_SEGUNDOS", 8),
                horario_ativo=env_bool("HORARIO_ATIVO", False),
                fuso_horario=os.getenv("FUSO_HORARIO", "America/Sao_Paulo").strip(),
                modo_fora_horario=os.getenv("MODO_FORA_HORARIO", "atender_com_aviso").strip(),
                horario_semana=os.getenv("HORARIO_SEMANA", "08:00-18:00").strip() or None,
                horario_sabado=os.getenv("HORARIO_SABADO", "08:00-12:00").strip() or None,
                horario_domingo=os.getenv("HORARIO_DOMINGO", "").strip() or None,
                descricao_horario=os.getenv("DESCRICAO_HORARIO", "").strip() or None,
                cooldown_aviso_fechado_horas=env_int("COOLDOWN_AVISO_FECHADO_HORAS", 6),
                modo_teste=bool(numeros_teste),
                numeros_teste=numeros_teste or None,
                ativo=True,
            )
            db.add(empresa)
            db.commit()
            db.refresh(empresa)
            print(f"3. Empresa criada: [{empresa.id}] {empresa.nome} (instância: {empresa.evolution_instance})")
        else:
            print(f"3. Empresa já existe: [{empresa.id}] {empresa.nome}")

        email_admin = os.getenv("SUPERADMIN_EMAIL", "admin@ermelinda.com").strip().lower()
        senha_admin = os.getenv("ADMIN_SENHA", "").strip()

        admin = db.query(Usuario).filter(Usuario.email == email_admin).first()
        if not admin:
            if len(senha_admin) < 12 or senha_admin == "admin123":
                raise RuntimeError("Defina ADMIN_SENHA forte (>= 12 caracteres) no .env antes de rodar seed.py.")
            admin = Usuario(
                empresa_id=None,
                nome="Administrador Geral",
                email=email_admin,
                senha_hash=gerar_hash_senha(senha_admin),
                papel="superadmin",
                ativo=True,
            )
            db.add(admin)
            db.commit()
            print(f"4. Super Admin criado: {email_admin} (senha: ADMIN_SENHA do .env)")
        else:
            print(f"4. Super Admin já existe: {email_admin}")
    finally:
        db.close()


if __name__ == "__main__":
    inicializar_banco()