from calendar import monthrange
from decimal import Decimal
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.db import transaction
from django.db.models import Count, DateTimeField, DecimalField, ExpressionWrapper, F, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from catalogo.models import Pedido, PedidoItem, Producto

from .forms import AdminUserCreationForm, ProductoForm

METODOS_PAGO_TIENDA = (
    Pedido.MetodoPago.EFECTIVO_TIENDA,
    Pedido.MetodoPago.TARJETA_TIENDA,
    Pedido.MetodoPago.TRANSFERENCIA_TIENDA,
)
REPORT_TIMEZONE = ZoneInfo("America/Bogota")
MONTH_LABELS = (
    "Ene", "Feb", "Mar", "Abr", "May", "Jun",
    "Jul", "Ago", "Sep", "Oct", "Nov", "Dic",
)


def _sales_summary(orders):
    totals = orders.aggregate(total=Sum("total"), orders=Count("pk"))
    total = totals["total"] or Decimal("0.00")
    order_count = totals["orders"]
    units = (
        PedidoItem.objects.filter(pedido__in=orders.values("pk"))
        .aggregate(total=Sum("cantidad"))["total"]
        or 0
    )
    return {
        "total": total,
        "orders": order_count,
        "units": units,
        "average": total / order_count if order_count else Decimal("0.00"),
    }


def _growth_label(current, previous):
    if not previous:
        return "Nuevo" if current else "Sin ventas"
    percentage = (current - previous) * 100 / previous
    return f"{percentage:+.1f}%"


def _monthly_totals(orders):
    rows = (
        orders.annotate(
            month=TruncMonth("_sale_date", tzinfo=REPORT_TIMEZONE)
        )
        .values("month")
        .annotate(total=Sum("total"))
    )
    return {row["month"].month: row["total"] for row in rows}


def _period_bounds(year, end_date):
    start = timezone.make_aware(datetime(year, 1, 1), REPORT_TIMEZONE)
    end = timezone.make_aware(
        datetime.combine(end_date + timedelta(days=1), time.min),
        REPORT_TIMEZONE,
    )
    return start, end


def admin_required(view_func):
    @login_required(login_url="/panel-admin/login/")
    def _wrapped_view(request, *args, **kwargs):
        if not request.user.is_staff:
            return redirect("/")
        return view_func(request, *args, **kwargs)

    return _wrapped_view


def admin_login(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("gestion_admin:admin_panel")

    if request.method == "POST":
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            if user.is_staff:
                login(request, user)
                return redirect("gestion_admin:admin_panel")
            messages.error(request, "Este usuario no tiene permisos de administrador.")
    else:
        form = AuthenticationForm()

    return render(request, "admin/login.html", {"form": form, "titulo": "Login administrativo"})


def admin_logout(request):
    logout(request)
    return redirect("gestion_admin:login")



@admin_required
def admin_panel(request):
    return render(request, "admin/admin_panel.html")


@admin_required
def reportes_admin(request):
    today = timezone.now().astimezone(REPORT_TIMEZONE).date()
    year_options = list(range(today.year, today.year - 5, -1))
    requested_year = request.GET.get("year", str(today.year))
    try:
        selected_year = int(requested_year)
    except (TypeError, ValueError):
        selected_year = today.year
        messages.warning(request, "El año indicado no es válido; se muestra el actual.")
    if selected_year not in year_options:
        selected_year = today.year
        messages.warning(request, "El año solicitado no está disponible.")

    cutoff_date = today if selected_year == today.year else datetime(
        selected_year, 12, 31
    ).date()
    previous_cutoff = datetime(
        selected_year - 1,
        cutoff_date.month,
        min(
            cutoff_date.day,
            monthrange(selected_year - 1, cutoff_date.month)[1],
        ),
    ).date()
    current_start, current_end = _period_bounds(selected_year, cutoff_date)
    previous_start, previous_end = _period_bounds(
        selected_year - 1,
        previous_cutoff,
    )

    paid_orders = (
        Pedido.objects.filter(estado=Pedido.Estado.PAGADO)
        .annotate(
            _sale_date=Coalesce(
                "pagado_en",
                "creado",
                output_field=DateTimeField(),
            )
        )
    )
    current_orders = paid_orders.filter(
        _sale_date__gte=current_start,
        _sale_date__lt=current_end,
    )
    previous_orders = paid_orders.filter(
        _sale_date__gte=previous_start,
        _sale_date__lt=previous_end,
    )
    current = _sales_summary(current_orders)
    previous = _sales_summary(previous_orders)
    current_months = _monthly_totals(current_orders)
    previous_months = _monthly_totals(previous_orders)

    comparison_months = []
    largest_month = max(
        [
            *current_months.values(),
            *previous_months.values(),
            Decimal("0.00"),
        ]
    )
    for month_number in range(1, cutoff_date.month + 1):
        current_total = current_months.get(month_number, Decimal("0.00"))
        previous_total = previous_months.get(month_number, Decimal("0.00"))
        comparison_months.append(
            {
                "label": MONTH_LABELS[month_number - 1],
                "current_total": current_total,
                "previous_total": previous_total,
                "current_width": (
                    int(current_total * 100 / largest_month)
                    if largest_month
                    else 0
                ),
                "previous_width": (
                    int(previous_total * 100 / largest_month)
                    if largest_month
                    else 0
                ),
            }
        )

    current_methods = {
        row["metodo_pago"]: row["total"] or Decimal("0.00")
        for row in current_orders.values("metodo_pago").annotate(
            total=Sum("total")
        )
    }
    previous_methods = {
        row["metodo_pago"]: row["total"] or Decimal("0.00")
        for row in previous_orders.values("metodo_pago").annotate(
            total=Sum("total")
        )
    }
    largest_method = max(
        [
            *current_methods.values(),
            *previous_methods.values(),
            Decimal("0.00"),
        ]
    )
    payment_comparison = []
    for method, label in Pedido.MetodoPago.choices:
        current_total = current_methods.get(method, Decimal("0.00"))
        previous_total = previous_methods.get(method, Decimal("0.00"))
        if not current_total and not previous_total:
            continue
        payment_comparison.append(
            {
                "label": label,
                "current_total": current_total,
                "previous_total": previous_total,
                "current_width": (
                    int(current_total * 100 / largest_method)
                    if largest_method
                    else 0
                ),
                "previous_width": (
                    int(previous_total * 100 / largest_method)
                    if largest_method
                    else 0
                ),
            }
        )

    revenue_per_item = ExpressionWrapper(
        F("precio_unitario") * F("cantidad"),
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )
    top_products = (
        PedidoItem.objects.filter(pedido__in=current_orders.values("pk"))
        .values("nombre_producto")
        .annotate(
            units=Sum("cantidad"),
            revenue=Sum(revenue_per_item),
        )
        .order_by("-revenue", "nombre_producto")[:5]
    )
    period_cutoff_label = (
        f"hasta el {cutoff_date.day} de "
        f"{MONTH_LABELS[cutoff_date.month - 1]}"
    )

    return render(
        request,
        "admin/reportes.html",
        {
            "year_options": year_options,
            "selected_year": selected_year,
            "previous_year": selected_year - 1,
            "period_cutoff_label": period_cutoff_label,
            "current": current,
            "previous": previous,
            "revenue_growth": _growth_label(current["total"], previous["total"]),
            "orders_growth": _growth_label(current["orders"], previous["orders"]),
            "monthly_comparison": comparison_months,
            "payment_comparison": payment_comparison,
            "top_products": top_products,
            "has_sales": bool(current["orders"] or previous["orders"]),
        },
    )


@admin_required
def pedidos_admin(request):
    pedidos = (
        Pedido.objects.filter(metodo_pago__in=METODOS_PAGO_TIENDA)
        .prefetch_related("items")
        .order_by("-creado")
    )
    return render(request, "admin/pedidos.html", {"pedidos": pedidos})


@admin_required
@require_POST
def confirmar_pago_tienda(request, pedido_id):
    with transaction.atomic():
        pedido = get_object_or_404(
            Pedido.objects.select_for_update(), pk=pedido_id
        )
        if pedido.metodo_pago not in METODOS_PAGO_TIENDA:
            messages.error(request, "Solo puedes confirmar pagos realizados en tienda.")
            return redirect("gestion_admin:pedidos_admin")
        if pedido.estado != Pedido.Estado.PENDIENTE:
            messages.warning(request, "El pedido ya no está pendiente de pago.")
            return redirect("gestion_admin:pedidos_admin")

        items = list(
            PedidoItem.objects.filter(pedido=pedido)
            .select_related("producto")
            .order_by("producto_id")
        )
        products = {
            producto.pk: producto
            for producto in Producto.objects.select_for_update().filter(
                pk__in=[item.producto_id for item in items if item.producto_id]
            ).order_by("pk")
        }
        cantidades = {}
        for item in items:
            if item.producto_id:
                cantidades[item.producto_id] = (
                    cantidades.get(item.producto_id, 0) + item.cantidad
                )

        for producto_id, cantidad in cantidades.items():
            producto = products[producto_id]
            other_reservations = (
                PedidoItem.objects.filter(
                    producto_id=producto_id,
                    pedido__estado=Pedido.Estado.PENDIENTE,
                )
                .exclude(pedido=pedido)
                .aggregate(total=Sum("cantidad"))["total"]
                or 0
            )
            if producto.stock - other_reservations < cantidad:
                messages.error(
                    request,
                    f"No hay stock suficiente para confirmar '{producto.nombre}'.",
                )
                return redirect("gestion_admin:pedidos_admin")

        for producto_id, cantidad in cantidades.items():
            producto = products[producto_id]
            producto.stock -= cantidad
            producto.save(update_fields=("stock",))

        pedido.estado = Pedido.Estado.PAGADO
        pedido.pagado_en = timezone.now()
        pedido.save(update_fields=("estado", "pagado_en"))

    messages.success(request, f"Pago del pedido #{pedido.pk} confirmado.")
    return redirect("gestion_admin:pedidos_admin")


@admin_required
@require_POST
def cancelar_pedido_tienda(request, pedido_id):
    with transaction.atomic():
        pedido = get_object_or_404(
            Pedido.objects.select_for_update(), pk=pedido_id
        )
        if pedido.metodo_pago not in METODOS_PAGO_TIENDA:
            messages.error(request, "Solo puedes cancelar pedidos con pago en tienda.")
        elif pedido.estado != Pedido.Estado.PENDIENTE:
            messages.warning(request, "Solo se pueden cancelar pedidos pendientes.")
        else:
            pedido.estado = Pedido.Estado.CANCELADO
            pedido.save(update_fields=("estado",))
            messages.success(request, f"Pedido #{pedido.pk} cancelado.")
    return redirect("gestion_admin:pedidos_admin")


@admin_required
def usuario_nuevo(request):
    if not request.user.is_superuser:
        messages.error(request, "Solo un superusuario puede crear administradores.")
        return redirect("gestion_admin:admin_panel")

    if request.method == "POST":
        form = AdminUserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            messages.success(request, f"Usuario '{user.username}' creado correctamente.")
            return redirect("gestion_admin:admin_panel")
    else:
        form = AdminUserCreationForm()

    return render(request, "admin/usuario_form.html", {"form": form})





@admin_required
def productos_admin(request):
    productos = Producto.objects.all().order_by("nombre")
    return render(request, "admin/producto_list.html", {"productos": productos})



@admin_required
def producto_nuevo(request):
    if request.method == "POST":
        form = ProductoForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, "Producto creado correctamente.")
            return redirect("gestion_admin:productos_admin")
    else:
        form = ProductoForm()

    return render(request, "admin/productos.form.html", {"form": form, "titulo": "Nuevo producto"})




@admin_required
def producto_editar(request, producto_id):
    producto = get_object_or_404(Producto, pk=producto_id)
    if request.method == "POST":
        form = ProductoForm(request.POST, request.FILES, instance=producto)
        if form.is_valid():
            form.save()
            messages.success(request, "Producto actualizado correctamente.")
            return redirect("gestion_admin:productos_admin")
    else:
        form = ProductoForm(instance=producto)

    return render(request, "admin/productos.form.html", {"form": form, "titulo": "Editar producto", "producto": producto})



@admin_required
def producto_eliminar(request, producto_id):
    producto = get_object_or_404(Producto, pk=producto_id)
    if request.method == "POST":
        nombre = producto.nombre
        producto.delete()
        messages.success(request, f"Producto '{nombre}' eliminado correctamente.")
        return redirect("gestion_admin:productos_admin")

    return render(request, "admin/productos_confirmar_delete.html", {"producto": producto})


@admin_required
def ofertas_admin(request):
    productos = Producto.objects.all().order_by("nombre")
    selected_id = request.GET.get("producto_id") or request.POST.get("producto_id")
    selected = get_object_or_404(Producto, pk=selected_id) if selected_id else None
    max_ofertas = Producto.objects.filter(oferta=True).count()

    if request.method == "POST":
        producto_id = request.POST.get("producto_id")
        if not producto_id:
            messages.error(request, "Debes seleccionar un producto para gestionar su oferta.")
            return render(
                request,
                "admin/ofertas.html",
                {
                    "productos": productos,
                    "selected": selected,
                    "selected_id": selected_id,
                    "max_ofertas": max_ofertas,
                },
            )
    
        producto = get_object_or_404(Producto, pk=producto_id)
        activar_oferta = request.POST.get("oferta") == "on"
        precio_oferta = request.POST.get("precio_oferta")
        limite_oferta = request.POST.get("limite_oferta")

        if activar_oferta:
            if not precio_oferta:
                messages.error(request, "Debes ingresar un precio para la oferta.")
            elif not limite_oferta or int(limite_oferta) < 1:
                messages.error(request, "El límite de oferta debe ser mayor a cero.")
            else:
                producto.oferta = True
                producto.precio_oferta = Decimal(precio_oferta)
                producto.limite_oferta = int(limite_oferta)
                producto.oferta_restante = int(limite_oferta)
                producto.save()
                messages.success(request, f"Oferta guardada para '{producto.nombre}'.")
                return redirect("gestion_admin:ofertas_admin")
        else:
            producto.oferta = False
            producto.precio_oferta = None
            producto.limite_oferta = None
            producto.oferta_restante = None
            producto.save()
            messages.success(request, f"Oferta desactivada para '{producto.nombre}'.")
            return redirect("gestion_admin:ofertas_admin")

        selected = producto
        selected_id = producto.pk

    context = {
        "productos": productos,
        "selected": selected,
        "selected_id": selected_id,
        "max_ofertas": max_ofertas,
    }
    return render(request, "admin/ofertas.html", context)
