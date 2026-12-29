"""The page with changes that would make the work fit."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.shortcuts import redirect, render
from .advice import recommend
from .local_ai import DraftError
from .options import OptionGone, apply_change, find_options

DONE = {"extra": "已增加讀書時間", "split": "已允許拆分這一步", "shorten": "已縮短步驟的時間", "pause": "已暫停這項課業"}


def salt(request):
    return f"plan-option-{request.user.pk}"


@login_required
def plan_options(request):
    from .views import pending_override, preview_address
    if request.method == "POST" and "token" in request.POST:
        try:
            kind, data = signing.loads(request.POST["token"], salt=salt(request), max_age=3600)
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=request.user.pk)
                apply_change(request.user, kind, data)
        except (signing.BadSignature, OptionGone):
            messages.error(request, "課業或時間已經變更，請重新查看建議")
            return redirect("plan_options")
        messages.success(request, f"{DONE[kind]}，以下是重新計算的安排，接受後才會存到週曆")
        return redirect(preview_address(request))
    found = find_options(request.user, override=pending_override(request))
    context = {**found, "back": preview_address(request)}
    for option in found["options"]:
        if option["kind"] in DONE:
            option["token"] = signing.dumps([option["kind"], option["data"]], salt=salt(request))
    if request.method == "POST" and found["options"]:
        try:
            choice, context["sentences"] = recommend(found)
            found["options"][choice]["suggested"] = True
            context["suggested"] = found["options"][choice]["title"]
        except DraftError as exc:
            context["error"] = str(exc)
    return render(request, "plan_options.html", context)
