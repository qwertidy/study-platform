"""Setting a new password with a recovery code, because the site cannot send e-mail.

A code has about 100 bits, so it cannot be guessed and a plain hash of it is enough.
"""
import hashlib
import hmac
import secrets
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.db import transaction
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from .models import RecoveryCode

LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no I, L, O, 0 or 1
WRONG = "使用者名稱或備用碼不正確"


def digest(code):
    return hashlib.sha256("".join(c for c in code.upper() if c.isalnum()).encode()).hexdigest()


def new_code(user):
    """Replace the user's code and return the new one. It is shown once and never stored."""
    code = "-".join("".join(secrets.choice(LETTERS) for _ in range(5)) for _ in range(4))
    RecoveryCode.objects.update_or_create(user=user, defaults={"digest": digest(code)})
    return code


class RecoverForm(SetPasswordForm):
    """SetPasswordForm once the user is known; checks the code before the password is saved."""
    field_order = ["username", "code", "new_password1", "new_password2"]
    username = forms.CharField(label="使用者名稱", max_length=150, widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}))
    code = forms.CharField(label="備用碼", max_length=60, help_text="在「我的帳號」建立的 20 個字元。", widget=forms.TextInput(attrs={"autocomplete": "off"}))

    def __init__(self, data=None):
        super().__init__(get_user_model()(), data)
        self.fields["new_password1"].widget.attrs.pop("autofocus", None)

    def clean(self):
        name, code = self.cleaned_data.get("username"), self.cleaned_data.get("code")
        if name and code:
            saved = RecoveryCode.objects.select_for_update().select_related("user").filter(user__username=name, user__is_active=True).first()
            if not hmac.compare_digest(saved.digest if saved else "", digest(code)):
                raise forms.ValidationError(WRONG)
            self.user = saved.user
        return super().clean()


@never_cache
def recover(request):
    if request.user.is_authenticated:
        return redirect("account")
    with transaction.atomic():
        form = RecoverForm(request.POST if request.method == "POST" else None)
        if form.is_valid():
            user = form.save()  # signs out every other device
            RecoveryCode.objects.filter(user=user).delete()
            messages.success(request, "密碼已更新，請用新密碼登入。備用碼已失效，登入後可到「我的帳號」重新建立。")
            return redirect("login")
    return render(request, "recover.html", {"form": form})
