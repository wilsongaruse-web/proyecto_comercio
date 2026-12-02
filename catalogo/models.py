from django.conf import settings
from django.db import models


class Producto(models.Model):
    nombre = models.CharField(max_length=160)
    precio = models.DecimalField(max_digits=10, decimal_places=2)
    stock = models.PositiveIntegerField(default=0)
    imagen = models.ImageField(upload_to='productos/', blank=True, null=True)
    oferta = models.BooleanField(default=False)
    precio_oferta = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    limite_oferta = models.PositiveIntegerField(null=True, blank=True)
    oferta_restante = models.PositiveIntegerField(null=True, blank=True)
    categoria = models.CharField(max_length=80, default='general')

    def __str__(self):
        return self.nombre

    def precio_actual(self):
        if self.oferta and self.precio_oferta is not None and self.oferta_restante:
            return self.precio_oferta
        return self.precio


class CarritoItem(models.Model):
    session_key = models.CharField(max_length=40)
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE)
    cantidad = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("session_key", "producto"),
                name="unique_session_producto",
            ),
        ]

    def subtotal(self):
        return self.producto.precio_actual() * self.cantidad


class Pedido(models.Model):
    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente de pago"
        PAGADO = "pagado", "Pagado"
        CANCELADO = "cancelado", "Cancelado"

    class MetodoPago(models.TextChoices):
        WOMPI = "wompi", "Pago en línea (Wompi)"
        EFECTIVO_TIENDA = "efectivo_tienda", "Efectivo en tienda"
        TARJETA_TIENDA = "tarjeta_tienda", "Tarjeta en tienda"
        TRANSFERENCIA_TIENDA = "transferencia_tienda", "Transferencia en tienda"

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pedidos",
    )
    session_key = models.CharField(max_length=40)
    estado = models.CharField(
        max_length=12,
        choices=Estado.choices,
        default=Estado.PENDIENTE,
    )
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    creado = models.DateTimeField(auto_now_add=True)
    pagado_en = models.DateTimeField(null=True, blank=True, db_index=True)
    metodo_pago = models.CharField(
        max_length=24,
        choices=MetodoPago.choices,
        default=MetodoPago.EFECTIVO_TIENDA,
    )
    telefono_whatsapp = models.CharField(max_length=20, blank=True)
    whatsapp_consentido = models.BooleanField(default=False)
    wompi_reference = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
    )
    wompi_transaction_id = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
    )
    wompi_estado = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return f"Pedido #{self.pk} ({self.get_estado_display()})"


class PedidoItem(models.Model):
    pedido = models.ForeignKey(
        Pedido,
        on_delete=models.CASCADE,
        related_name="items",
    )
    producto = models.ForeignKey(
        Producto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    nombre_producto = models.CharField(max_length=160)
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    cantidad = models.PositiveIntegerField()

    def subtotal(self):
        return self.precio_unitario * self.cantidad
