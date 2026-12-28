import json
import logging

logger = logging.getLogger(__name__)


class FreshDayAtSignIn:
    """Each review sign-in finds today not yet started, so Login can be tried
    again by the next reviewer, and the days since the last one filled in."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        username = ""
        if request.method == "POST" and request.path == "/api/auth/login/":
            try:
                username = str(json.loads(request.body).get("username", ""))
            except (ValueError, AttributeError):
                pass
        response = self.get_response(request)
        if username and response.status_code == 200:
            try:
                from .data import start_fresh_day

                start_fresh_day(username)
            except Exception:  # noqa: BLE001 - never cost a sign-in
                logger.exception("could not prepare the demo day")
        return response
