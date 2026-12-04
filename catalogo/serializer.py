from rest_framework import serializers
from .models import Producto

class CatalogoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Producto
        fields = [
            'id',
            'nombre',
            'precio',
            'imagen',
            'categoria'
        ]
