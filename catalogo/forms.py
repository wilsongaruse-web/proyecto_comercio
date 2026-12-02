from django import forms
from django.core.validators import RegexValidator

from .models import Pedido


class FinalizarPedidoForm(forms.Form):
    metodo_pago = forms.ChoiceField(
        choices=Pedido.MetodoPago.choices,
        label="Forma de pago",
        widget=forms.RadioSelect,
    )
    telefono_whatsapp = forms.CharField(
        label="WhatsApp (incluye el código de país, por ejemplo +573001234567)",
        max_length=20,
        validators=[
            RegexValidator(
                regex=r"^\+[1-9]\d{7,14}$",
                message="Ingresa el número en formato internacional, por ejemplo +573001234567.",
            )
        ],
    )
    whatsapp_consentido = forms.BooleanField(
        label="Acepto recibir por WhatsApp la confirmación y novedades de este pedido de Empanadas ED.",
        required=True,
    )
