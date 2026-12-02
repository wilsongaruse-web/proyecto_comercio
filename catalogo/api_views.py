import json
import logging

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from rest_framework import viewsets

from .models import Pedido, Producto
from .payments import WompiTransactionError, apply_wompi_transaction, verify_wompi_event
from .serializer import CatalogoSerializer

logger = logging.getLogger(__name__)


class CatalogoViewSet(viewsets.ModelViewSet):
    queryset = Producto.objects.all()
    serializer_class = CatalogoSerializer


@csrf_exempt
@require_POST
def wompi_webhook(request):
    if not settings.WOMPI_EVENTS_SECRET:
        logger.error("Wompi webhook rejected because its event secret is not configured.")
        return JsonResponse({"error": "Webhook not configured"}, status=503)

    try:
        payload = json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    if not isinstance(payload, dict) or not verify_wompi_event(
        payload,
        request.headers.get("X-Event-Checksum", ""),
    ):
        logger.warning("Rejected Wompi webhook with an invalid checksum.")
        return JsonResponse({"error": "Invalid checksum"}, status=403)

    if payload.get("event") != "transaction.updated":
        return JsonResponse({"received": True})
    if payload.get("environment") != "test":
        logger.warning("Rejected Wompi webhook from a non-test environment.")
        return JsonResponse({"error": "Unexpected environment"}, status=400)

    event_data = payload.get("data")
    if not isinstance(event_data, dict):
        return JsonResponse({"error": "Missing event data"}, status=400)
    transaction_data = event_data.get("transaction")
    if not isinstance(transaction_data, dict):
        return JsonResponse({"error": "Missing transaction"}, status=400)

    pedido = Pedido.objects.filter(
        wompi_reference=transaction_data.get("reference"),
        metodo_pago=Pedido.MetodoPago.WOMPI,
    ).first()
    if pedido is None:
        logger.warning(
            "Wompi webhook references an unknown order: %s",
            transaction_data.get("reference"),
        )
        return JsonResponse({"error": "Order not found"}, status=404)

    try:
        apply_wompi_transaction(pedido, transaction_data)
    except WompiTransactionError as error:
        logger.error(
            "Wompi transaction did not match order %s: %s",
            pedido.pk,
            error,
        )
        return JsonResponse({"received": True, "processed": False})

    return JsonResponse({"received": True})
