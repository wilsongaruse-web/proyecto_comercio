import json
import logging
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger(__name__)


def _meta_error_detail(error):
    try:
        response_data = json.loads(error.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, OSError):
        return f"Meta respondió HTTP {error.code} sin un detalle legible."

    if not isinstance(response_data, dict):
        return f"Meta respondió HTTP {error.code} sin un detalle de error."
    meta_error = response_data.get("error")
    if not isinstance(meta_error, dict):
        return f"Meta respondió HTTP {error.code} sin un detalle de error."

    code = meta_error.get("code")
    message = meta_error.get("message")
    if code is not None and isinstance(message, str):
        return f"Meta {code}: {message[:300]}"
    if isinstance(message, str):
        return f"Meta: {message[:300]}"
    return f"Meta respondió HTTP {error.code}."


def send_order_whatsapp_notifications(pedido):
    required_settings = {
        "WHATSAPP_ACCESS_TOKEN": settings.WHATSAPP_ACCESS_TOKEN,
        "WHATSAPP_PHONE_NUMBER_ID": settings.WHATSAPP_PHONE_NUMBER_ID,
        "WHATSAPP_ORDER_TEMPLATE": settings.WHATSAPP_ORDER_TEMPLATE,
    }
    missing = [name for name, value in required_settings.items() if not value]
    if missing:
        detail = f"Falta configurar: {', '.join(missing)}."
        logger.warning(
            "WhatsApp order notification not sent for order %s; %s",
            pedido.pk,
            detail,
        )
        return [detail]

    products = "; ".join(
        f"{item.cantidad} x {item.nombre_producto}"
        for item in pedido.items.all()
    )
    parameters = [
        str(pedido.pk),
        products,
        f"{pedido.total:.2f}",
        pedido.get_metodo_pago_display(),
        pedido.get_estado_display(),
    ]
    template = {
        "name": settings.WHATSAPP_ORDER_TEMPLATE,
        "language": {"code": settings.WHATSAPP_TEMPLATE_LANGUAGE},
        "components": [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": value} for value in parameters
                ],
            }
        ],
    }
    endpoint = (
        f"https://graph.facebook.com/{settings.WHATSAPP_GRAPH_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    recipients = {}
    failures = []
    if pedido.whatsapp_consentido:
        customer_number = pedido.telefono_whatsapp.lstrip("+")
        recipients[customer_number] = "cliente"
    else:
        failures.append("Cliente: no se envió porque falta su consentimiento.")

    if settings.WHATSAPP_ADMIN_NUMBER:
        admin_number = settings.WHATSAPP_ADMIN_NUMBER.lstrip("+")
        if admin_number in recipients:
            recipients[admin_number] = "cliente y administrador"
        else:
            recipients[admin_number] = "administrador"
    else:
        failures.append("Administrador: falta configurar WHATSAPP_ADMIN_NUMBER.")

    for recipient, role in recipients.items():
        if not re.fullmatch(r"[1-9]\d{7,14}", recipient):
            detail = "número inválido; usa formato internacional, solo dígitos y código de país."
            logger.error(
                "WhatsApp recipient rejected for order %s (%s): %s",
                pedido.pk,
                role,
                detail,
            )
            failures.append(f"{role.capitalize()}: {detail}")
            continue

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": recipient,
            "type": "template",
            "template": template,
        }
        request = Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=10) as response:
                if response.status < 200 or response.status >= 300:
                    detail = f"Meta respondió HTTP {response.status}."
                    logger.error(
                        "WhatsApp delivery failed for order %s (%s): %s",
                        pedido.pk,
                        role,
                        detail,
                    )
                    failures.append(f"{role.capitalize()}: {detail}")
        except HTTPError as error:
            detail = _meta_error_detail(error)
            logger.error(
                "WhatsApp delivery failed for order %s (%s): %s",
                pedido.pk,
                role,
                detail,
            )
            failures.append(f"{role.capitalize()}: {detail}")
        except (URLError, TimeoutError) as error:
            reason = error.reason if isinstance(error, URLError) else "timeout"
            detail = f"No se pudo conectar con Meta: {reason}."
            logger.error(
                "WhatsApp request failed for order %s (%s): %s",
                pedido.pk,
                role,
                detail,
            )
            failures.append(f"{role.capitalize()}: {detail}")

    return failures
