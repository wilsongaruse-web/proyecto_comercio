import hashlib
import hmac
import json
import logging
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import Pedido, PedidoItem, Producto

logger = logging.getLogger(__name__)


class WompiConfigurationError(Exception):
    pass


class WompiRequestError(Exception):
    pass


class WompiTransactionError(Exception):
    pass


def wompi_is_configured():
    return all(
        (
            settings.WOMPI_PUBLIC_KEY,
            settings.WOMPI_PRIVATE_KEY,
            settings.WOMPI_INTEGRITY_SECRET,
            settings.WOMPI_EVENTS_SECRET,
        )
    )


def create_wompi_checkout_url(request, pedido):
    if not wompi_is_configured():
        raise WompiConfigurationError(
            "Faltan las llaves de Wompi Sandbox en la configuración del servidor."
        )

    amount_in_cents = int(pedido.total * 100)
    currency = "COP"
    integrity = hashlib.sha256(
        (
            f"{pedido.wompi_reference}{amount_in_cents}"
            f"{currency}{settings.WOMPI_INTEGRITY_SECRET}"
        ).encode("utf-8")
    ).hexdigest()
    redirect_url = request.build_absolute_uri(
        reverse("catalogo:pedido_creado", args=[pedido.pk])
    )
    query = urlencode(
        {
            "public-key": settings.WOMPI_PUBLIC_KEY,
            "currency": currency,
            "amount-in-cents": amount_in_cents,
            "reference": pedido.wompi_reference,
            "signature:integrity": integrity,
            "redirect-url": redirect_url,
        }
    )
    return f"{settings.WOMPI_CHECKOUT_URL}?{query}"


def _transaction_amount_in_cents(pedido):
    return int(pedido.total * 100)


def apply_wompi_transaction(pedido, wompi_transaction):
    if wompi_transaction.get("reference") != pedido.wompi_reference:
        raise WompiTransactionError("La referencia de pago no coincide.")
    if wompi_transaction.get("currency") != "COP":
        raise WompiTransactionError("La moneda del pago no coincide.")
    if wompi_transaction.get("amount_in_cents") != _transaction_amount_in_cents(pedido):
        raise WompiTransactionError("El monto del pago no coincide con el pedido.")

    status = wompi_transaction.get("status", "")
    transaction_id = wompi_transaction.get("id")

    with transaction.atomic():
        locked_pedido = Pedido.objects.select_for_update().get(pk=pedido.pk)
        if locked_pedido.estado == Pedido.Estado.CANCELADO:
            if status == "APPROVED":
                logger.error(
                    "Wompi approved payment for canceled order %s",
                    locked_pedido.pk,
                )
                raise WompiTransactionError(
                    "El pedido fue cancelado; se requiere revisión administrativa."
                )
            if (
                locked_pedido.wompi_transaction_id == transaction_id
                and locked_pedido.wompi_estado == status
            ):
                return locked_pedido
            return locked_pedido

        if (
            locked_pedido.estado == Pedido.Estado.PAGADO
            and status == "APPROVED"
            and locked_pedido.wompi_transaction_id
            and locked_pedido.wompi_transaction_id != transaction_id
        ):
            logger.error(
                "Wompi reported a second approved transaction for order %s",
                locked_pedido.pk,
            )
            raise WompiTransactionError(
                "El pedido ya tiene un pago aprobado; se requiere revisión administrativa."
            )

        locked_pedido.wompi_estado = status
        if transaction_id:
            locked_pedido.wompi_transaction_id = transaction_id

        if status == "APPROVED" and locked_pedido.estado != Pedido.Estado.PAGADO:
            order_items = list(
                PedidoItem.objects.filter(pedido=locked_pedido)
                .select_related("producto")
                .order_by("producto_id")
            )
            products = {
                product.pk: product
                for product in Producto.objects.select_for_update().filter(
                    pk__in=[
                        item.producto_id for item in order_items if item.producto_id
                    ]
                )
            }
            for item in order_items:
                producto = products.get(item.producto_id)
                if producto is None:
                    continue
                if producto.stock < item.cantidad:
                    raise WompiTransactionError(
                        f"Stock insuficiente para el producto '{item.nombre_producto}'."
                    )
                producto.stock -= item.cantidad
                producto.save(update_fields=("stock",))
            locked_pedido.estado = Pedido.Estado.PAGADO
            locked_pedido.pagado_en = timezone.now()
        elif (
            status in {"DECLINED", "ERROR", "VOIDED"}
            and locked_pedido.estado == Pedido.Estado.PENDIENTE
        ):
            locked_pedido.estado = Pedido.Estado.CANCELADO

        locked_pedido.save(
            update_fields=(
                "estado",
                "pagado_en",
                "wompi_estado",
                "wompi_transaction_id",
            )
        )
        return locked_pedido


def fetch_wompi_transaction(transaction_id):
    if not settings.WOMPI_PRIVATE_KEY:
        raise WompiConfigurationError(
            "Falta la llave privada de Wompi Sandbox para verificar el pago."
        )
    url = (
        f"{settings.WOMPI_API_BASE_URL.rstrip('/')}/transactions/"
        f"{quote(transaction_id, safe='')}"
    )
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {settings.WOMPI_PRIVATE_KEY}",
        },
    )
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        logger.warning("Wompi transaction lookup returned HTTP %s", error.code)
        raise WompiRequestError(
            "Wompi no pudo verificar la transacción."
        ) from error
    except (URLError, TimeoutError) as error:
        logger.warning("Wompi transaction lookup failed: %s", error.reason if isinstance(error, URLError) else "timeout")
        raise WompiRequestError(
            "No se pudo conectar con Wompi para verificar el pago."
        ) from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise WompiRequestError(
            "Wompi devolvió una respuesta inválida."
        ) from error

    if not isinstance(payload, dict):
        raise WompiRequestError("Wompi devolvió una respuesta inválida.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise WompiRequestError("Wompi devolvió una respuesta sin transacción.")
    return data


def verify_wompi_event(payload, header_checksum=""):
    secret = settings.WOMPI_EVENTS_SECRET
    signature = payload.get("signature")
    data = payload.get("data")
    timestamp = payload.get("timestamp")
    if not secret or not isinstance(signature, dict) or not isinstance(data, dict):
        return False

    properties = signature.get("properties")
    checksum = signature.get("checksum")
    if (
        not isinstance(properties, list)
        or not properties
        or not isinstance(checksum, str)
        or not checksum
        or type(timestamp) not in (str, int)
    ):
        return False
    if not isinstance(header_checksum, str):
        return False
    if header_checksum and header_checksum.lower() != checksum.lower():
        return False

    values = []
    for property_path in properties:
        if not isinstance(property_path, str):
            return False
        value = data
        for path_part in property_path.split("."):
            if not isinstance(value, dict) or path_part not in value:
                return False
            value = value[path_part]
        if value is None:
            return False
        values.append(str(value))

    source = "".join(values) + str(timestamp) + secret
    expected_checksum = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return hmac.compare_digest(expected_checksum.lower(), checksum.lower())
