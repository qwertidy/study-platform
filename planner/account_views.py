"""The student's own account: change the password, or delete the account with all its data."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from .backup import BackupError, export, is_empty, restore
from .forms import DeleteAccountForm, RecoveryCodeForm, RestoreForm
from .models import RecoveryCode
from .recovery import new_code


def is_shared(user):
    """The demo account is shown in class, so nobody may lock the others out of it."""
    return settings.PUBLIC_DEMO and user.username == "demo"


@never_cache
@login_required
def account(request):
    shared, action = is_shared(request.user), request.POST.get("action")
    if shared and request.method == "POST":
        messages.error(request, "展示帳號不能修改密碼或刪除")
        return redirect("account")
    password_form = PasswordChangeForm(request.user, request.POST if action == "password" else None)
    password_form.fields["old_password"].widget.attrs.pop("autofocus", None)
    delete_form = DeleteAccountForm(request.POST if action == "delete" else None, user=request.user)
    code_form = RecoveryCodeForm(request.POST if action == "code" else None, user=request.user, prefix="code")
    code = new_code(request.user) if action == "code" and code_form.is_valid() else None
    if action == "password" and password_form.is_valid():
        update_session_auth_hash(request, password_form.save())
        messages.success(request, "密碼已更新，其他裝置需要重新登入")
        return redirect("account")
    if action == "delete" and delete_form.is_valid():
        user = request.user
        with transaction.atomic():
            user.delete()  # uploaded files are removed with their records
        logout(request)
        messages.success(request, "帳號與所有資料都已刪除")
        return redirect("login")
    return render(request, "account.html", {"password_form": password_form, "delete_form": delete_form, "code_form": code_form, "code": code, "code_made": RecoveryCode.objects.filter(user=request.user).first(), "shared": shared, "restore_form": RestoreForm() if is_empty(request.user) else None})


@login_required
def export_data(request):
    response = JsonResponse(export(request.user), json_dumps_params={"ensure_ascii": False, "indent": 1})
    response["Content-Disposition"] = f'attachment; filename="study-backup-{timezone.localdate():%Y%m%d}.json"'
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_POST
def restore_data(request):
    form = RestoreForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, form.errors["file"][0])
        return redirect("account")
    raw = form.cleaned_data["file"].read()
    try:
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)  # a second submit waits, then finds data
            if not is_empty(request.user):
                raise BackupError("這個帳號已經有資料，只能還原到還沒有資料的帳號")
            count = restore(request.user, raw)
    except BackupError as exc:
        messages.error(request, str(exc))
        return redirect("account")
    messages.success(request, f"已還原 {count} 項課業與相關設定。講義和公告圖片不在備份中，需要重新上傳。")
    return redirect("dashboard")
