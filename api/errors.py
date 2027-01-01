"""Errors as application/problem+json (RFC 9457), in the shape the front end expects.

`code` is what the front end reads; `detail` is shown to the user for codes it does not know, so it
is always written for them.
"""

from fastapi.responses import JSONResponse

# Code and detail of the errors raised by the framework.
HTTP_ERRORS = {
    400: ("BAD_REQUEST", "Richiesta non valida"),
    401: ("UNAUTHENTICATED", "Accedi per continuare"),
    403: ("FORBIDDEN", "Non hai i permessi per questa operazione"),
    404: ("NOT_FOUND", "Elemento non trovato"),
    405: ("METHOD_NOT_ALLOWED", "Operazione non ammessa"),
    413: ("PAYLOAD_TOO_LARGE", "La richiesta è troppo grande"),
    415: ("UNSUPPORTED_MEDIA_TYPE", "Formato della richiesta non ammesso"),
    500: ("INTERNAL_ERROR", "Si è verificato un errore. Riprova più tardi."),
    503: ("SERVICE_UNAVAILABLE", "Servizio non disponibile"),
}


# Status and detail of the broken domain rules (tirocinio_smart.rules.RuleViolation).
RULE_ERRORS = {
    "SKILL_TOO_LONG": (422, "Ogni skill può avere al massimo 50 caratteri"),
    "TOO_MANY_SKILLS": (422, "Puoi indicare al massimo 30 skill per tipo"),
    "INVALID_TIME_RANGE": (422, "L'orario di uscita deve essere successivo a quello di ingresso"),
    "ENTRY_IN_FUTURE": (422, "Non puoi registrare giornate future"),
    "ENTRY_BEFORE_START": (422, "Non puoi registrare giornate precedenti l'inizio del tirocinio"),
    "WRONG_PASSWORD": (422, "La password attuale non è corretta"),
    "HOST_TUTOR_REQUIRED": (422, "Scegli il tutor ospitante"),
    "CONFIRMATION_MISMATCH": (422, "L'email di conferma non è quella del tirocinante"),
    "VALIDATION_ERROR": (422, "Dati non validi"),
    "PASSWORD_CHANGE_REQUIRED": (403, "Prima di continuare scegli una nuova password"),
    "TEMPORARY_PASSWORD_EXPIRED": (
        403,
        "La password provvisoria è scaduta: chiedine un'altra all'amministratore",
    ),
    "PASSWORD_ALREADY_CHOSEN": (409, "Hai già scelto la tua password: accedi con quella"),
    "CANNOT_RESET_SELF": (409, "Per la tua password usa il cambio password"),
    "FORBIDDEN": (403, "Non hai i permessi per questa operazione"),
    "ENTRY_OVERLAP": (409, "La voce si sovrappone a un'altra dello stesso giorno"),
    "ENTRY_LOCKED": (409, "La voce è stata approvata e non si può più modificare"),
    "ENTRY_CHANGED": (409, "La giornata è cambiata nel frattempo"),
    "REGISTER_CHANGED": (409, "Il registro è cambiato nel frattempo"),
    "REGISTER_NOT_APPROVABLE": (409, "Il registro non si può ancora approvare"),
    "INTERNSHIP_NOT_ACTIVE": (409, "Il tirocinio non è attivo"),
    "INTERNSHIP_STATE_INVALID": (409, "La richiesta è cambiata nel frattempo"),
    "INTERNSHIP_ALREADY_OPEN": (409, "Hai già un tirocinio in corso o in attesa"),
    "PROMOTER_TUTOR_REQUIRED": (409, "Prima scegli il tutor promotore nel tuo profilo"),
    "PROMOTER_TUTOR_LOCKED": (409, "Non puoi cambiare tutor promotore con un tirocinio aperto"),
    "OFFER_NOT_AVAILABLE": (409, "L'offerta non è più disponibile"),
    "AGREEMENT_INACTIVE": (409, "La convenzione con il soggetto ospitante è disattivata"),
    "EMAIL_ALREADY_USED": (409, "Esiste già un utente con questa email"),
    "VAT_NUMBER_ALREADY_USED": (409, "Esiste già un soggetto ospitante con questa partita IVA"),
    "TRAINEE_CODE_TAKEN": (409, "Il codice identificativo è già in uso"),
    "USER_DEACTIVATED": (409, "L'utente è disattivato"),
    "USER_NOT_DEACTIVATED": (409, "L'utente non è disattivato"),
    "CANNOT_DEACTIVATE_SELF": (409, "Non puoi disattivare il tuo account"),
    "TRAINEE_CODE_REQUIRED": (422, "Il codice identificativo è obbligatorio"),
    "ENTRY_DAILY_LIMIT_EXCEEDED": (422, "Puoi registrare al massimo {limit} ore al giorno"),
    "ENTRY_ON_WEEKEND": (422, "Non puoi registrare giornate di sabato o di domenica"),
    "ENTRY_DEADLINE_EXPIRED": (422, "Termine di inserimento superato (giorni concessi: {limit})"),
    "FEATURE_DISABLED": (403, "Funzione non attiva"),
    "SETTINGS_CHANGED": (409, "Le impostazioni sono state cambiate: ricaricale"),
    "TRAINEE_MUST_BE_ERASED": (409, "Un tirocinante si elimina, non si disattiva"),
    "NOT_A_TRAINEE": (409, "L'utente non è un tirocinante"),
    "TRAINEE_HAS_ACTIVE_INTERNSHIP": (409, "Il tirocinante ha un tirocinio in corso"),
    "REPLACEMENT_HOST_TUTOR_REQUIRED": (409, "Scegli il tutor ospitante che subentra"),
    "REPLACEMENT_PROMOTER_TUTOR_REQUIRED": (409, "Scegli il tutor promotore che subentra"),
}


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, detail: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.headers = headers


def problem(
    status: int,
    code: str,
    detail: str,
    errors: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
    limit: int | None = None,
) -> JSONResponse:
    body: dict[str, object] = {"status": status, "code": code, "detail": detail}
    if limit is not None:
        body["limit"] = limit
    if errors:
        body["errors"] = errors
    return JSONResponse(
        body, status_code=status, headers=headers, media_type="application/problem+json"
    )


def http_problem(status: int, headers: dict[str, str] | None = None) -> JSONResponse:
    code, detail = HTTP_ERRORS.get(status, ("HTTP_ERROR", "Richiesta non riuscita"))
    return problem(status, code, detail, headers=headers)
