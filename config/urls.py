from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from planner.health import health
from planner.recovery import recover
from planner.views import register

urlpatterns = [path("health/", health, name="health"), path("accounts/recover/", recover, name="recover"), path("accounts/register/", register, name="register"), path("accounts/login/", auth_views.LoginView.as_view(template_name="login.html"), name="login"), path("accounts/logout/", auth_views.LogoutView.as_view(next_page="login"), name="logout"), path("", include("planner.urls"))]
if not settings.PUBLIC_DEMO:
    urlpatterns += [path("admin/", admin.site.urls)]
