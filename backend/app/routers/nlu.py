"""Endpoints de la capa NLU: probar el tool calling sin Telegram.

`/interpret` procesa texto; `/transcribe` convierte audio a texto; `/voice`
encadena ambas (audio → texto → acciones), tal como hará el bot en la Fase 3.
"""

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.orm import Session

from app.tenancy import get_tenant_db as get_db
from app.nlu import memoria
from app.nlu.agente import reiniciar, responder
from app.nlu.transcriber import get_transcriber
from app.schemas.nlu import (
    AccionOut,
    AnotarRequest,
    InterpretRequest,
    InterpretResponse,
    ReiniciarRequest,
    TranscribeResponse,
    VoiceResponse,
)

router = APIRouter(prefix="/nlu", tags=["nlu"])


def _a_response(resultado) -> dict:
    acciones = [
        AccionOut(tool=a.tool, argumentos=a.argumentos, resultado=a.resultado)
        for a in resultado.acciones
    ]
    return {
        "respuesta": resultado.respuesta,
        "acciones": acciones,
        "pantallas": resultado.pantallas,
        "proveedor": resultado.proveedor,
    }


@router.post("/interpret", response_model=InterpretResponse)
def interpretar(
    data: InterpretRequest, db: Session = Depends(get_db)
) -> InterpretResponse:
    """Atiende un mensaje en lenguaje natural: el agente actúa y responde."""
    return InterpretResponse(
        **_a_response(
            responder(
                db, data.texto, conversacion=data.conversacion, historial=data.historial
            )
        )
    )


@router.post("/reiniciar", status_code=204)
def reiniciar_conversacion(
    data: ReiniciarRequest, db: Session = Depends(get_db)
) -> None:
    """Olvida la memoria de una conversación (empezar «en limpio»)."""
    reiniciar(db, data.conversacion)


@router.post("/anotar", status_code=204)
def anotar(data: AnotarRequest, db: Session = Depends(get_db)) -> None:
    """Deja constancia en la memoria de algo hecho con un botón del canal."""
    memoria.anotar(db, data.conversacion, data.usuario, data.asistente)


@router.post("/transcribe", response_model=TranscribeResponse)
async def transcribir(file: UploadFile = File(...)) -> TranscribeResponse:
    """Transcribe un archivo de audio a texto (Whisper)."""
    audio = await file.read()
    return TranscribeResponse(texto=get_transcriber().transcribe(audio))


@router.post("/voice", response_model=VoiceResponse)
async def voz(
    file: UploadFile = File(...), db: Session = Depends(get_db)
) -> VoiceResponse:
    """Audio → transcripción → interpretación con acciones (flujo del bot)."""
    audio = await file.read()
    texto = get_transcriber().transcribe(audio)
    return VoiceResponse(texto=texto, **_a_response(responder(db, texto)))
