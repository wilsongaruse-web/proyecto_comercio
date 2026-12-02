from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.forms import AuthenticationForm
from django.shortcuts import redirect, render

from .forms import RegistroForm


def home(request):
    return render(request, "home.html")


def registro(request):
    form = RegistroForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        usuario = form.save()
        login(request, usuario)
        messages.success(request, "Tu cuenta fue creada correctamente.")
        return redirect("home")

    return render(request, "registro.html", {"form": form})


def iniciar_sesion(request):
    if request.user.is_authenticated:
        if request.user.is_staff:
            return redirect("gestion_admin:admin_panel")
        return redirect("home")

    form = AuthenticationForm(
        request,
        data=request.POST if request.method == "POST" else None,
    )
    if request.method == "POST" and form.is_valid():
        usuario = form.get_user()
        login(request, usuario)
        messages.success(request, "Iniciaste sesión correctamente.")
        if usuario.is_staff:
            return redirect("gestion_admin:admin_panel")
        return redirect("home")

    return render(request, "iniciar_sesion.html", {"form": form})