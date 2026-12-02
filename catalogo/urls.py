from django.urls import include, path
from . import views
from . import api_views
from rest_framework import routers
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

app_name = "catalogo"

router = routers.DefaultRouter()
router.register(r"catalogo", api_views.CatalogoViewSet)
urlpatterns = [
    path("", views.catalogo, name="catalogo"),
    path("carrito/", views.ver_carrito, name="ver_carrito"),
    path(
        "api/wompi/webhook/",
        api_views.wompi_webhook,
        name="wompi_webhook",
    ),
    path(
        "carrito/finalizar/",
        views.finalizar_compra,
        name="finalizar_compra",
    ),
    path(
        "pedido/<int:pedido_id>/",
        views.pedido_creado,
        name="pedido_creado",
    ),
    path(
        "carrito/agregar/<int:producto_id>/",
        views.agregar_al_carrito,
        name="agregar_al_carrito",
    ),
    path(
        "carrito/eliminar/<int:item_id>/",
        views.eliminar_del_carrito,
        name="eliminar_del_carrito",
    ),
    path(
        "carrito/aumentar/<int:item_id>/",
        views.aumentar_cantidad,
        name="aumentar_cantidad",
    ),
    path(
        "carrito/disminuir/<int:item_id>/",
        views.disminuir_cantidad,
        name="disminuir_cantidad",
    ),
    path("api/", include(router.urls)),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path(
        "api/schema/swagger/",
        SpectacularSwaggerView.as_view(url_name="catalogo:schema"),
        name="swagger-ui",
    ),
    path(
        "api/schema/redoc/",
        SpectacularRedocView.as_view(url_name="catalogo:schema"),
        name="redoc",
    ),
]