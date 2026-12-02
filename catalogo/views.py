from decimal import Decimal
import logging
import uuid

from django.contrib import messages
from django.db import transaction
from django.db.models import Case, DecimalField, F, Q, Sum, When
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from .forms import FinalizarPedidoForm
from .models import CarritoItem, Pedido, PedidoItem, Producto
from .notifications import send_order_whatsapp_notifications
from .payments import (
    WompiConfigurationError,
    WompiRequestError,
    WompiTransactionError,
    apply_wompi_transaction,
    create_wompi_checkout_url,
    fetch_wompi_transaction,
    wompi_is_configured,
)

logger = logging.getLogger(__name__)


def _session_key(request):
    if request.session.session_key is None:
        request.session.create()
    return request.session.session_key


def _reserved_stock(product_ids):
    return {
        row["producto_id"]: row["total"]
        for row in (
            PedidoItem.objects.filter(
                producto_id__in=product_ids,
                pedido__estado=Pedido.Estado.PENDIENTE,
            )
            .values("producto_id")
            .annotate(total=Sum("cantidad"))
        )
    }


def catalogo(request):
    categoria = request.GET.get("categoria", "")
    orden = request.GET.get("sort", "ofertas")
    productos = Producto.objects.all()

    if categoria:
        productos = productos.filter(categoria=categoria)

    precio_actual = Case(
        When(
            oferta=True,
            precio_oferta__isnull=False,
            oferta_restante__gt=0,
            then=F("precio_oferta"),
        ),
        default=F("precio"),
        output_field=DecimalField(max_digits=10, decimal_places=2),
    )
    productos = productos.annotate(_precio_actual=precio_actual)

    if orden == "nombre":
        productos = productos.order_by("nombre", "id")
    elif orden == "precio_asc":
        productos = productos.order_by("_precio_actual", "nombre")
    elif orden == "precio_desc":
        productos = productos.order_by("-_precio_actual", "nombre")
    else:
        productos = productos.order_by("-oferta", "-id")

    session_key = _session_key(request)
    items_carrito = CarritoItem.objects.filter(session_key=session_key)
    cantidades_en_carrito = {
        item.producto_id: item.cantidad for item in items_carrito
    }
    total_items = items_carrito.aggregate(total=Sum("cantidad"))["total"] or 0
    reservas = _reserved_stock([producto.pk for producto in productos])

    for producto in productos:
        producto.en_carrito = cantidades_en_carrito.get(producto.id, 0)
        producto.disponible_restante = max(
            producto.stock
            - reservas.get(producto.id, 0)
            - producto.en_carrito,
            0,
        )

    ofertas = Producto.objects.filter(
        oferta=True,
        precio_oferta__isnull=False,
        oferta_restante__gt=0,
    ).order_by("nombre")
    categorias = (
        Producto.objects.order_by()
        .values_list("categoria", flat=True)
        .distinct()
        .order_by("categoria")
    )

    return render(
        request,
        "catalogo/catalogo.html",
        {
            "productos": productos,
            "ofertas": ofertas,
            "total_items": total_items,
            "categorias": categorias,
            "categoria_seleccionada": categoria,
            "orden_seleccionado": orden,
        },
    )


def ver_carrito(request):
    session_key = _session_key(request)
    items = CarritoItem.objects.filter(session_key=session_key).select_related(
        "producto"
    )
    total = sum(item.subtotal() for item in items)
    return render(request, "catalogo/carrito.html", {"items": items, "total": total})


@require_POST
def agregar_al_carrito(request, producto_id):
    producto = get_object_or_404(Producto, id=producto_id)

    try:
        cantidad_ingresada = int(request.POST.get("cantidad", 1))
    except (TypeError, ValueError):
        cantidad_ingresada = 0

    if cantidad_ingresada < 1:
        error = "La cantidad debe ser un número entero mayor a cero."
        messages.error(request, error)
        return redirect("catalogo:catalogo")

    if producto.stock <= 0:
        error = f"El producto '{producto.nombre}' se encuentra agotado."
        messages.error(request, error)
        return redirect("catalogo:catalogo")

    session_key = _session_key(request)
    item = CarritoItem.objects.filter(
        session_key=session_key, producto=producto
    ).first()
    cantidad_actual = item.cantidad if item else 0
    nueva_cantidad = cantidad_actual + cantidad_ingresada
    reservado = _reserved_stock([producto.pk]).get(producto.pk, 0)

    if nueva_cantidad + reservado > producto.stock:
        error = f"No hay más stock disponible para '{producto.nombre}'."
        messages.warning(request, error)
        return redirect("catalogo:catalogo")

    if item is None:
        item = CarritoItem(session_key=session_key, producto=producto)
    item.cantidad = nueva_cantidad
    item.save()

    messages.success(request, f"¡{producto.nombre} agregado al carrito!")
    return redirect("catalogo:catalogo")


@require_POST
def eliminar_del_carrito(request, item_id):
    item = get_object_or_404(
        CarritoItem, id=item_id, session_key=_session_key(request)
    )
    item.delete()
    return redirect("catalogo:ver_carrito")


@require_POST
def aumentar_cantidad(request, item_id):
    item = get_object_or_404(
        CarritoItem, id=item_id, session_key=_session_key(request)
    )
    reservado = _reserved_stock([item.producto_id]).get(item.producto_id, 0)
    if item.cantidad + reservado < item.producto.stock:
        item.cantidad += 1
        item.save()
    else:
        messages.warning(
            request, f"No hay más stock disponible para '{item.producto.nombre}'."
        )
    return redirect("catalogo:ver_carrito")


@require_POST
def disminuir_cantidad(request, item_id):
    item = get_object_or_404(
        CarritoItem, id=item_id, session_key=_session_key(request)
    )
    if item.cantidad > 1:
        item.cantidad -= 1
        item.save()
    else:
        item.delete()
    return redirect("catalogo:ver_carrito")


@require_http_methods(["GET", "POST"])
def finalizar_compra(request):
    session_key = _session_key(request)
    items = list(
        CarritoItem.objects.filter(session_key=session_key).select_related(
            "producto"
        )
    )
    if not items:
        messages.error(request, "Tu carrito está vacío.")
        return redirect("catalogo:ver_carrito")

    form = FinalizarPedidoForm(
        request.POST if request.method == "POST" else None
    )
    if request.method == "GET":
        return render(
            request,
            "catalogo/checkout.html",
            {
                "form": form,
                "items": items,
                "total": sum(item.subtotal() for item in items),
            },
        )

    if not form.is_valid():
        return render(
            request,
            "catalogo/checkout.html",
            {
                "form": form,
                "items": items,
                "total": sum(item.subtotal() for item in items),
            },
        )

    metodo_pago = form.cleaned_data["metodo_pago"]
    if (
        metodo_pago == Pedido.MetodoPago.WOMPI
        and not wompi_is_configured()
    ):
        form.add_error(
            None,
            "El pago en línea no está disponible todavía: faltan las llaves de Wompi Sandbox.",
        )
        return render(
            request,
            "catalogo/checkout.html",
            {
                "form": form,
                "items": items,
                "total": sum(item.subtotal() for item in items),
            },
        )

    with transaction.atomic():
        productos = {}
        for item in items:
            producto = Producto.objects.select_for_update().get(pk=item.producto_id)
            productos[producto.pk] = producto

        reservas = _reserved_stock(list(productos))
        for item in items:
            producto = productos[item.producto_id]
            disponible = producto.stock - reservas.get(producto.pk, 0)
            if item.cantidad > disponible:
                form.add_error(
                    None,
                    f"No hay stock suficiente de '{producto.nombre}' para completar el pedido.",
                )
                return render(
                    request,
                    "catalogo/checkout.html",
                    {
                        "form": form,
                        "items": items,
                        "total": sum(cart_item.subtotal() for cart_item in items),
                    },
                )

        pedido = Pedido.objects.create(
            usuario=request.user if request.user.is_authenticated else None,
            session_key=session_key,
            metodo_pago=metodo_pago,
            telefono_whatsapp=form.cleaned_data["telefono_whatsapp"],
            whatsapp_consentido=form.cleaned_data["whatsapp_consentido"],
        )
        if metodo_pago == Pedido.MetodoPago.WOMPI:
            pedido.wompi_reference = f"PEDIDO-{pedido.pk}-{uuid.uuid4().hex[:12]}"
            pedido.save(update_fields=("wompi_reference",))

        detalles = []
        total = Decimal("0.00")

        for item in items:
            producto = productos[item.producto_id]
            precio = producto.precio_actual()
            detalles.append(
                PedidoItem(
                    pedido=pedido,
                    producto=producto,
                    nombre_producto=producto.nombre,
                    precio_unitario=precio,
                    cantidad=item.cantidad,
                )
            )
            total += precio * item.cantidad

        PedidoItem.objects.bulk_create(detalles)
        pedido.total = total
        pedido.save(update_fields=("total",))
        CarritoItem.objects.filter(session_key=session_key).delete()

    notification_failures = send_order_whatsapp_notifications(pedido)
    if notification_failures:
        messages.warning(
            request,
            "Pedido creado, pero hubo problemas con WhatsApp: "
            + " ".join(notification_failures),
        )

    if metodo_pago == Pedido.MetodoPago.WOMPI:
        try:
            return redirect(create_wompi_checkout_url(request, pedido))
        except WompiConfigurationError as error:
            logger.error("Wompi checkout configuration error: %s", error)
            messages.error(request, str(error))
            return redirect("catalogo:pedido_creado", pedido_id=pedido.pk)

    return redirect("catalogo:pedido_creado", pedido_id=pedido.pk)


def pedido_creado(request, pedido_id):
    session_key = _session_key(request)
    pedidos = Pedido.objects.filter(pk=pedido_id)
    if request.user.is_authenticated:
        pedidos = pedidos.filter(Q(usuario=request.user) | Q(session_key=session_key))
    else:
        pedidos = pedidos.filter(session_key=session_key)

    pedido = get_object_or_404(pedidos.prefetch_related("items"), pk=pedido_id)
    payment_notice = ""
    transaction_id = request.GET.get("id")

    if transaction_id and pedido.metodo_pago == Pedido.MetodoPago.WOMPI:
        try:
            wompi_transaction = fetch_wompi_transaction(transaction_id)
            pedido = apply_wompi_transaction(pedido, wompi_transaction)
            if pedido.estado == Pedido.Estado.PAGADO:
                payment_notice = "Pago confirmado por Wompi."
            elif pedido.wompi_estado:
                payment_notice = (
                    f"Estado informado por Wompi: {pedido.wompi_estado}. "
                    "El pedido todavía no está pagado."
                )
        except (WompiConfigurationError, WompiRequestError, WompiTransactionError) as error:
            logger.warning(
                "Could not verify Wompi payment for order %s: %s",
                pedido.pk,
                error,
            )
            payment_notice = (
                "No pudimos verificar el pago todavía. "
                "El pedido se mantiene pendiente; vuelve a consultar más tarde."
            )

    return render(
        request,
        "catalogo/pedido_creado.html",
        {"pedido": pedido, "payment_notice": payment_notice},
    )
