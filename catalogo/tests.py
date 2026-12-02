import hashlib
import json
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.contrib.auth import get_user_model
from unittest.mock import MagicMock, patch

from .models import CarritoItem, Pedido, PedidoItem, Producto
from .notifications import send_order_whatsapp_notifications


class CatalogoOfertaTests(TestCase):
	def test_filtro_de_categoria_y_orden_por_precio_actual(self):
		regular = Producto.objects.create(
			nombre="Empanada regular",
			precio=100,
			stock=5,
			categoria="empanadas",
		)
		oferta = Producto.objects.create(
			nombre="Empanada con oferta",
			precio=200,
			precio_oferta=50,
			stock=5,
			oferta=True,
			oferta_restante=2,
			categoria="empanadas",
		)
		Producto.objects.create(
			nombre="Bebida",
			precio=20,
			stock=5,
			categoria="bebidas",
		)

		response = self.client.get(
			"/catalogo/",
			{"categoria": "empanadas", "sort": "precio_asc"},
		)

		self.assertEqual(
			list(response.context["productos"]),
			[oferta, regular],
		)

	def test_catalogo_muestra_ofertas_activas_en_contexto(self):
		activa = Producto.objects.create(
			nombre="Empanada en oferta",
			precio=100,
			precio_oferta=80,
			stock=5,
			oferta=True,
			oferta_restante=2,
		)
		Producto.objects.create(
			nombre="Oferta agotada",
			precio=100,
			precio_oferta=80,
			stock=0,
			oferta=True,
			oferta_restante=0,
		)

		response = self.client.get("/catalogo/")

		self.assertEqual(response.status_code, 200)
		self.assertEqual(list(response.context["ofertas"]), [activa])
		self.assertContains(response, "¡Hay productos en oferta!")
		self.assertContains(response, "Empanada en oferta")
		self.assertContains(response, "Oferta agotada")


class CarritoTests(TestCase):
	def setUp(self):
		self.producto = Producto.objects.create(
			nombre="Empanada de queso",
			precio=100,
			stock=3,
		)

	def test_agregar_producto_y_calcular_subtotal(self):
		response = self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		)

		self.assertRedirects(response, reverse("catalogo:catalogo"))
		item = CarritoItem.objects.get(producto=self.producto)
		self.assertEqual(item.cantidad, 1)
		self.assertEqual(item.subtotal(), 100)

	def test_carrito_separado_por_sesion(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		)

		otro_cliente = self.client_class()
		response = otro_cliente.get(reverse("catalogo:ver_carrito"))

		self.assertEqual(response.status_code, 200)
		self.assertQuerySetEqual(response.context["items"], [])
		self.assertEqual(CarritoItem.objects.count(), 1)

	def test_no_permite_agregar_mas_que_el_stock(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk]),
			{"cantidad": 4},
		)

		self.assertFalse(CarritoItem.objects.exists())

	def test_no_permite_superar_el_stock_acumulando_pedidos(self):
		url = reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		self.client.post(url, {"cantidad": 2})
		self.client.post(url, {"cantidad": 2})

		item = CarritoItem.objects.get(producto=self.producto)
		self.assertEqual(item.cantidad, 2)

	def test_cambios_al_carrito_requieren_post(self):
		response = self.client.get(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		)

		self.assertEqual(response.status_code, 405)

	def test_finalizar_compra_crea_pedido_pendiente_y_vacia_carrito(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk]),
			{"cantidad": 2},
		)

		with patch(
			"catalogo.views.send_order_whatsapp_notifications",
			return_value=[],
		):
			response = self.client.post(
				reverse("catalogo:finalizar_compra"),
				{
					"metodo_pago": Pedido.MetodoPago.EFECTIVO_TIENDA,
					"telefono_whatsapp": "+573001234567",
					"whatsapp_consentido": "on",
				},
			)

		pedido = Pedido.objects.get()
		item_pedido = PedidoItem.objects.get(pedido=pedido)
		self.assertRedirects(
			response,
			reverse("catalogo:pedido_creado", args=[pedido.pk]),
		)
		self.assertEqual(pedido.estado, Pedido.Estado.PENDIENTE)
		self.assertEqual(pedido.total, 200)
		self.assertEqual(item_pedido.nombre_producto, self.producto.nombre)
		self.assertEqual(item_pedido.cantidad, 2)
		self.assertFalse(CarritoItem.objects.exists())
		self.assertContains(
			self.client.get(response.url),
			"Pendiente de pago",
		)

		otro_cliente = self.client_class()
		self.assertEqual(otro_cliente.get(response.url).status_code, 404)

	def test_checkout_muestra_formulario_y_metodos_de_pago(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		)

		response = self.client.get(reverse("catalogo:finalizar_compra"))

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, "Pago en línea (Wompi)")
		self.assertContains(response, "Efectivo en tienda")

	def test_no_crea_pedido_sin_consentimiento_de_whatsapp(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		)

		response = self.client.post(
			reverse("catalogo:finalizar_compra"),
			{
				"metodo_pago": Pedido.MetodoPago.EFECTIVO_TIENDA,
				"telefono_whatsapp": "+573001234567",
			},
		)

		self.assertEqual(response.status_code, 200)
		self.assertFalse(Pedido.objects.exists())
		self.assertTrue(CarritoItem.objects.exists())

	def test_muestra_el_motivo_del_fallo_de_whatsapp_al_cliente(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		)
		with patch(
			"catalogo.views.send_order_whatsapp_notifications",
			return_value=["Falta configurar WHATSAPP_ACCESS_TOKEN."],
		):
			response = self.client.post(
				reverse("catalogo:finalizar_compra"),
				{
					"metodo_pago": Pedido.MetodoPago.EFECTIVO_TIENDA,
					"telefono_whatsapp": "+573001234567",
					"whatsapp_consentido": "on",
				},
				follow=True,
			)

		self.assertContains(response, "WHATSAPP_ACCESS_TOKEN")


class WompiPaymentTests(TestCase):
	def setUp(self):
		self.producto = Producto.objects.create(
			nombre="Empanada de queso",
			precio=100,
			stock=4,
		)

	@override_settings(
		WOMPI_PUBLIC_KEY="pub_test_example",
		WOMPI_PRIVATE_KEY="prv_test_example",
		WOMPI_INTEGRITY_SECRET="integrity_example",
		WOMPI_EVENTS_SECRET="events_example",
	)
	def test_checkout_online_crea_referencia_y_redirige_a_wompi(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk]),
			{"cantidad": 2},
		)

		with patch(
			"catalogo.views.send_order_whatsapp_notifications",
			return_value=[],
		):
			response = self.client.post(
				reverse("catalogo:finalizar_compra"),
				{
					"metodo_pago": Pedido.MetodoPago.WOMPI,
					"telefono_whatsapp": "+573001234567",
					"whatsapp_consentido": "on",
				},
			)

		self.assertEqual(response.status_code, 302)
		pedido = Pedido.objects.get()
		query = parse_qs(urlparse(response["Location"]).query)
		self.assertTrue(pedido.wompi_reference.startswith(f"PEDIDO-{pedido.pk}-"))
		self.assertEqual(query["reference"][0], pedido.wompi_reference)
		self.assertEqual(query["amount-in-cents"][0], "20000")
		expected_integrity = hashlib.sha256(
			f"{pedido.wompi_reference}20000COPintegrity_example".encode("utf-8")
		).hexdigest()
		self.assertEqual(query["signature:integrity"][0], expected_integrity)
		self.assertEqual(pedido.estado, Pedido.Estado.PENDIENTE)
		self.assertEqual(self.producto.stock, 4)

	@override_settings(
		WOMPI_PUBLIC_KEY="",
		WOMPI_PRIVATE_KEY="",
		WOMPI_INTEGRITY_SECRET="",
		WOMPI_EVENTS_SECRET="",
	)
	def test_checkout_no_crea_pedido_si_falta_configuracion_wompi(self):
		self.client.post(
			reverse("catalogo:agregar_al_carrito", args=[self.producto.pk])
		)

		response = self.client.post(
			reverse("catalogo:finalizar_compra"),
			{
				"metodo_pago": Pedido.MetodoPago.WOMPI,
				"telefono_whatsapp": "+573001234567",
				"whatsapp_consentido": "on",
			},
		)

		self.assertEqual(response.status_code, 200)
		self.assertFalse(Pedido.objects.exists())
		self.assertTrue(CarritoItem.objects.exists())
		self.assertContains(response, "faltan las llaves de Wompi Sandbox")

	@override_settings(WOMPI_EVENTS_SECRET="events_example")
	def test_webhook_aprobado_confirma_pedido_y_descuenta_inventario(self):
		pedido = Pedido.objects.create(
			session_key="test-session",
			estado=Pedido.Estado.PENDIENTE,
			total=200,
			metodo_pago=Pedido.MetodoPago.WOMPI,
			wompi_reference="PEDIDO-1-abc123",
		)
		PedidoItem.objects.create(
			pedido=pedido,
			producto=self.producto,
			nombre_producto=self.producto.nombre,
			precio_unitario=100,
			cantidad=2,
		)
		transaction_data = {
			"id": "wompi-tx-1",
			"reference": pedido.wompi_reference,
			"status": "APPROVED",
			"amount_in_cents": 20000,
			"currency": "COP",
		}
		timestamp = 123456
		properties = [
			"transaction.id",
			"transaction.status",
			"transaction.amount_in_cents",
		]
		source = "wompi-tx-1APPROVED20000" + str(timestamp) + "events_example"
		checksum = hashlib.sha256(source.encode("utf-8")).hexdigest()
		payload = {
			"event": "transaction.updated",
			"data": {"transaction": transaction_data},
			"environment": "test",
			"signature": {"properties": properties, "checksum": checksum},
			"timestamp": timestamp,
		}

		response = self.client.post(
			reverse("catalogo:wompi_webhook"),
			data=json.dumps(payload),
			content_type="application/json",
			HTTP_X_EVENT_CHECKSUM=checksum,
		)

		self.assertEqual(response.status_code, 200)
		pedido.refresh_from_db()
		self.producto.refresh_from_db()
		self.assertEqual(pedido.estado, Pedido.Estado.PAGADO)
		self.assertEqual(pedido.wompi_transaction_id, "wompi-tx-1")
		self.assertIsNotNone(pedido.pagado_en)
		self.assertEqual(self.producto.stock, 2)

		response = self.client.post(
			reverse("catalogo:wompi_webhook"),
			data=json.dumps(payload),
			content_type="application/json",
			HTTP_X_EVENT_CHECKSUM=checksum,
		)
		self.assertEqual(response.status_code, 200)
		self.producto.refresh_from_db()
		self.assertEqual(self.producto.stock, 2)

		transaction_data["id"] = "wompi-tx-2"
		source = "wompi-tx-2APPROVED20000" + str(timestamp) + "events_example"
		second_checksum = hashlib.sha256(source.encode("utf-8")).hexdigest()
		payload["signature"]["checksum"] = second_checksum
		response = self.client.post(
			reverse("catalogo:wompi_webhook"),
			data=json.dumps(payload),
			content_type="application/json",
			HTTP_X_EVENT_CHECKSUM=second_checksum,
		)
		self.assertEqual(response.status_code, 200)
		self.assertFalse(response.json()["processed"])
		pedido.refresh_from_db()
		self.producto.refresh_from_db()
		self.assertEqual(pedido.wompi_transaction_id, "wompi-tx-1")
		self.assertEqual(self.producto.stock, 2)

	@override_settings(WOMPI_EVENTS_SECRET="events_example")
	def test_webhook_rechaza_checksum_invalido(self):
		response = self.client.post(
			reverse("catalogo:wompi_webhook"),
			data=json.dumps({"event": "transaction.updated"}),
			content_type="application/json",
			HTTP_X_EVENT_CHECKSUM="incorrect",
		)

		self.assertEqual(response.status_code, 403)


class WhatsAppNotificationTests(TestCase):
	def setUp(self):
		self.pedido = Pedido.objects.create(
			session_key="notification-session",
			total=2400,
			metodo_pago=Pedido.MetodoPago.EFECTIVO_TIENDA,
			telefono_whatsapp="+573001234567",
			whatsapp_consentido=True,
		)
		PedidoItem.objects.create(
			pedido=self.pedido,
			producto=None,
			nombre_producto="Empanada de queso",
			precio_unitario=1200,
			cantidad=2,
		)

	def test_envia_resumen_al_cliente_y_administrador_con_plantilla(self):
		fake_response = MagicMock()
		fake_response.status = 200
		fake_response.__enter__.return_value = fake_response

		with override_settings(
			WHATSAPP_ACCESS_TOKEN="test-token",
			WHATSAPP_PHONE_NUMBER_ID="test-phone-id",
			WHATSAPP_ADMIN_NUMBER="+571234567890",
		):
			with patch(
				"catalogo.notifications.urlopen",
				return_value=fake_response,
			) as mocked_urlopen:
				failures = send_order_whatsapp_notifications(self.pedido)

		self.assertEqual(failures, [])
		self.assertEqual(mocked_urlopen.call_count, 2)
		payloads = [
			json.loads(call.args[0].data.decode("utf-8"))
			for call in mocked_urlopen.call_args_list
		]
		self.assertEqual(
			{payload["to"] for payload in payloads},
			{"573001234567", "571234567890"},
		)
		parameters = payloads[0]["template"]["components"][0]["parameters"]
		self.assertEqual(parameters[0]["text"], str(self.pedido.pk))
		self.assertIn("Empanada de queso", parameters[1]["text"])

	def test_muestra_las_variables_de_configuracion_que_faltan(self):
		with override_settings(
			WHATSAPP_ACCESS_TOKEN="",
			WHATSAPP_PHONE_NUMBER_ID="",
			WHATSAPP_ORDER_TEMPLATE="",
		):
			failures = send_order_whatsapp_notifications(self.pedido)

		self.assertEqual(len(failures), 1)
		self.assertIn("WHATSAPP_ACCESS_TOKEN", failures[0])
		self.assertIn("WHATSAPP_PHONE_NUMBER_ID", failures[0])

	def test_muestra_el_error_de_meta_y_continua_con_el_otro_destinatario(self):
		meta_error = HTTPError(
			"https://graph.facebook.com/messages",
			400,
			"Bad Request",
			{},
			BytesIO(
				b'{"error":{"code":132001,"message":"template name does not exist"}}'
			),
		)
		successful_response = MagicMock()
		successful_response.status = 200
		successful_response.__enter__.return_value = successful_response

		with override_settings(
			WHATSAPP_ACCESS_TOKEN="test-token",
			WHATSAPP_PHONE_NUMBER_ID="test-phone-id",
			WHATSAPP_ADMIN_NUMBER="+571234567890",
		):
			with patch(
				"catalogo.notifications.urlopen",
				side_effect=[meta_error, successful_response],
			) as mocked_urlopen:
				failures = send_order_whatsapp_notifications(self.pedido)

		self.assertEqual(mocked_urlopen.call_count, 2)
		self.assertEqual(len(failures), 1)
		self.assertIn("Meta 132001", failures[0])
		self.assertIn("template name does not exist", failures[0])


class RegistroUsuarioTests(TestCase):
	def test_registro_crea_usuario_normal_y_inicia_sesion(self):
		response = self.client.post(
			reverse("registro"),
			{
				"username": "cliente_nuevo",
				"email": "cliente@example.com",
				"password1": "UnaClaveSegura123!",
				"password2": "UnaClaveSegura123!",
			},
			follow=True,
		)

		usuario = get_user_model().objects.get(username="cliente_nuevo")
		self.assertRedirects(response, reverse("home"))
		self.assertFalse(usuario.is_staff)
		self.assertFalse(usuario.is_superuser)
		self.assertIn("_auth_user_id", self.client.session)

	def test_registro_rechaza_contrasenas_distintas(self):
		response = self.client.post(
			reverse("registro"),
			{
				"username": "cliente_invalido",
				"email": "cliente@example.com",
				"password1": "UnaClaveSegura123!",
				"password2": "OtraClaveSegura123!",
			},
		)

		self.assertEqual(response.status_code, 200)
		self.assertFalse(
			get_user_model().objects.filter(username="cliente_invalido").exists()
		)

	def test_inicio_de_sesion_acepta_usuario_cliente(self):
		get_user_model().objects.create_user(
			username="cliente",
			password="UnaClaveSegura123!",
		)

		response = self.client.post(
			reverse("iniciar_sesion"),
			{
				"username": "cliente",
				"password": "UnaClaveSegura123!",
			},
		)

		self.assertRedirects(response, reverse("home"))
		self.assertIn("_auth_user_id", self.client.session)
