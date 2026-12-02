from datetime import datetime
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from zoneinfo import ZoneInfo

from catalogo.models import Pedido, PedidoItem, Producto


class AdminLoginRoutingTests(TestCase):
    def test_staff_login_redirects_to_admin_panel(self):
        user = get_user_model().objects.create_user(
            username="staff",
            password="ClaveDePrueba123!",
            is_staff=True,
        )

        response = self.client.post(
            reverse("iniciar_sesion"),
            {"username": user.username, "password": "ClaveDePrueba123!"},
        )

        self.assertRedirects(response, reverse("gestion_admin:admin_panel"))
        self.assertIn("_auth_user_id", self.client.session)

    def test_staff_sees_admin_panel_link(self):
        user = get_user_model().objects.create_user(
            username="staff_link",
            password="ClaveDePrueba123!",
            is_staff=True,
        )
        self.client.force_login(user)

        response = self.client.get(reverse("home"))

        self.assertContains(
            response,
            reverse("gestion_admin:admin_panel"),
            html=False,
        )


class AdminOfertasTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user(
            username="admin",
            password="123456",
            is_staff=True,
            is_superuser=True,
        )
        self.producto = Producto.objects.create(
            nombre="Empanada de queso",
            precio=1200,
            stock=10,
            oferta=False,
            precio_oferta=None,
            limite_oferta=None,
            oferta_restante=None,
        )

    def test_ofertas_admin_page_loads(self):
        self.client.login(username="admin", password="123456")
        response = self.client.get(reverse("gestion_admin:ofertas_admin"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Gestionar Ofertas")
        self.assertContains(response, "Empanada de queso")


class AdminStorePaymentTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(
            username="cajero",
            password="ClaveDePrueba123!",
            is_staff=True,
        )
        self.producto = Producto.objects.create(
            nombre="Empanada de queso",
            precio=1200,
            stock=5,
        )
        self.pedido = Pedido.objects.create(
            usuario=None,
            session_key="pedido-session",
            estado=Pedido.Estado.PENDIENTE,
            total=2400,
            metodo_pago=Pedido.MetodoPago.EFECTIVO_TIENDA,
        )
        PedidoItem.objects.create(
            pedido=self.pedido,
            producto=self.producto,
            nombre_producto=self.producto.nombre,
            precio_unitario=1200,
            cantidad=2,
        )
        self.client.force_login(self.admin)

    def test_staff_confirma_pago_y_descuenta_inventario(self):
        response = self.client.post(
            reverse(
                "gestion_admin:confirmar_pago_tienda",
                args=[self.pedido.pk],
            )
        )

        self.assertRedirects(response, reverse("gestion_admin:pedidos_admin"))
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, Pedido.Estado.PAGADO)
        self.assertEqual(self.producto.stock, 3)
        self.assertIsNotNone(self.pedido.pagado_en)

    def test_cancelar_pedido_libera_reserva_sin_descontar_inventario(self):
        response = self.client.post(
            reverse(
                "gestion_admin:cancelar_pedido_tienda",
                args=[self.pedido.pk],
            )
        )

        self.assertRedirects(response, reverse("gestion_admin:pedidos_admin"))
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, Pedido.Estado.CANCELADO)
        self.assertEqual(self.producto.stock, 5)

    def test_staff_panel_muestra_pedidos_de_tienda(self):
        response = self.client.get(reverse("gestion_admin:pedidos_admin"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Empanada de queso")
        self.assertContains(response, "Confirmar pago")


class AdminSalesReportTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(
            username="report_admin",
            password="ClaveDePrueba123!",
            is_staff=True,
        )
        self.client.force_login(self.admin)
        self.timezone = ZoneInfo("America/Bogota")
        self.current_year = timezone.now().astimezone(self.timezone).year
        self.current_paid_at = timezone.make_aware(
            datetime(self.current_year, 1, 1, 12, 0),
            self.timezone,
        )
        self.previous_paid_at = timezone.make_aware(
            datetime(self.current_year - 1, 1, 1, 12, 0),
            self.timezone,
        )

    def _create_order(
        self,
        order_number,
        total,
        method,
        paid_at,
        status=Pedido.Estado.PAGADO,
        items=(),
    ):
        pedido = Pedido.objects.create(
            session_key=f"report-session-{order_number}",
            estado=status,
            total=total,
            metodo_pago=method,
            pagado_en=paid_at,
        )
        for name, price, quantity in items:
            PedidoItem.objects.create(
                pedido=pedido,
                nombre_producto=name,
                precio_unitario=price,
                cantidad=quantity,
            )
        return pedido

    def test_compara_ventas_pagadas_y_excluye_pendientes_y_cancelados(self):
        self._create_order(
            "current-cash",
            9000,
            Pedido.MetodoPago.EFECTIVO_TIENDA,
            self.current_paid_at,
            items=(("Empanada de queso", 3000, 3),),
        )
        self._create_order(
            "current-transfer",
            6000,
            Pedido.MetodoPago.TRANSFERENCIA_TIENDA,
            self.current_paid_at,
            items=(("Empanada de pollo", 6000, 1),),
        )
        self._create_order(
            "previous-online",
            10000,
            Pedido.MetodoPago.WOMPI,
            self.previous_paid_at,
            items=(("Empanada de queso", 2500, 4),),
        )
        self._create_order(
            "pending",
            50000,
            Pedido.MetodoPago.EFECTIVO_TIENDA,
            self.current_paid_at,
            status=Pedido.Estado.PENDIENTE,
        )
        self._create_order(
            "cancelled",
            70000,
            Pedido.MetodoPago.WOMPI,
            self.current_paid_at,
            status=Pedido.Estado.CANCELADO,
        )

        response = self.client.get(reverse("gestion_admin:reportes_admin"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["current"]["total"], 15000)
        self.assertEqual(response.context["previous"]["total"], 10000)
        self.assertEqual(response.context["current"]["orders"], 2)
        self.assertEqual(response.context["current"]["units"], 4)
        self.assertEqual(response.context["revenue_growth"], "+50.0%")
        january = response.context["monthly_comparison"][0]
        self.assertEqual(january["current_total"], 15000)
        self.assertEqual(january["previous_total"], 10000)
        self.assertEqual(
            [row["nombre_producto"] for row in response.context["top_products"]],
            ["Empanada de queso", "Empanada de pollo"],
        )
        methods = {
            row["label"]: row["current_total"]
            for row in response.context["payment_comparison"]
        }
        self.assertEqual(methods["Efectivo en tienda"], 9000)
        self.assertEqual(methods["Transferencia en tienda"], 6000)

    def test_reporte_requiere_personal_autorizado(self):
        self.client.logout()
        customer = get_user_model().objects.create_user(
            username="report_customer",
            password="ClaveDePrueba123!",
        )
        self.client.force_login(customer)

        response = self.client.get(reverse("gestion_admin:reportes_admin"))

        self.assertRedirects(response, "/")


class AdminUsersTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.superuser = User.objects.create_superuser(
            username="admin1",
            email="admin1@example.com",
            password="123456segura",
        )
        self.staff_user = User.objects.create_user(
            username="encargado",
            password="123456segura",
            is_staff=True,
        )
        self.group = Group.objects.create(name="Gestion de productos")

    def test_superuser_can_create_staff_user_with_role(self):
        self.client.login(username="admin1", password="123456segura")
        response = self.client.post(
            reverse("gestion_admin:usuario_nuevo"),
            {
                "username": "nuevo_admin",
                "email": "nuevo@example.com",
                "password1": "UnaClaveSegura123!",
                "password2": "UnaClaveSegura123!",
                "is_staff": "on",
                "groups": [self.group.pk],
            },
        )

        self.assertRedirects(response, reverse("gestion_admin:admin_panel"))
        user = get_user_model().objects.get(username="nuevo_admin")
        self.assertTrue(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(list(user.groups.all()), [self.group])

    def test_staff_user_cannot_create_administrator(self):
        self.client.login(username="encargado", password="123456segura")
        response = self.client.get(reverse("gestion_admin:usuario_nuevo"), follow=True)

        self.assertEqual(response.redirect_chain[-1][0], reverse("gestion_admin:admin_panel"))
        self.assertEqual(get_user_model().objects.filter(username="nuevo_admin").count(), 0)

    def test_admin_can_log_out(self):
        self.client.login(username="admin1", password="123456segura")
        response = self.client.get(reverse("gestion_admin:logout"))

        self.assertRedirects(response, reverse("gestion_admin:login"))
        panel_response = self.client.get(reverse("gestion_admin:admin_panel"))
        self.assertRedirects(
            panel_response,
            f"{reverse('gestion_admin:login')}?next={reverse('gestion_admin:admin_panel')}",
        )
