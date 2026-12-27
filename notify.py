r"""
Telegram messages to the security phone (free). The token and chat are set on the Settings page.
Messages are sent in the background: if the internet is off, nothing else waits or breaks.
"""
import threading

API = "https://api.telegram.org/bot{token}/{method}"


def _post(token, method, data, files=None, timeout=15):
    import requests
    return requests.post(API.format(token=token, method=method), data=data, files=files, timeout=timeout)


def send_now(token, chat, text, photo_path=None):
    """Returns (ok, message). Used by the 'Send a test message' button and by send_later."""
    if not token or not chat:
        return False, "Telegram is not set up"
    try:
        if photo_path:
            with open(photo_path, "rb") as file:
                reply = _post(token, "sendPhoto", {"chat_id": chat, "caption": text[:1000]},
                              {"photo": ("alert.jpg", file.read(), "image/jpeg")})
        else:
            reply = _post(token, "sendMessage", {"chat_id": chat, "text": text[:4000]})
    except Exception as error:
        return False, f"Not sent: {error}"
    if reply.status_code != 200:
        try:
            return False, reply.json().get("description", reply.text[:200])
        except ValueError:
            return False, reply.text[:200]
    return True, "sent"


def send_later(token, chat, text, photo_path=None):
    if not token or not chat:
        return False
    threading.Thread(target=send_now, args=(token, chat, text, photo_path), daemon=True).start()
    return True


def find_chats(token):
    """The chats that wrote to the bot: [(chat_id, name)]. Used by the Settings page 'Find my chat' button."""
    try:
        data = _post(token, "getUpdates", {}).json()
    except Exception as error:
        return None, f"Not reachable: {error}"
    if not data.get("ok"):
        return None, data.get("description", "Wrong token")
    chats = {}
    for update in data.get("result", []):
        message = update.get("message") or update.get("channel_post") or update.get("my_chat_member") or {}
        chat = message.get("chat") or {}
        if chat:
            chats[str(chat["id"])] = chat.get("title") or chat.get("first_name") or chat.get("username") or ""
    return sorted(chats.items()), "ok"


def alert_text(kind, severity, place, camera, when, description="", link="", by=""):
    lines = [f"{severity.upper()}: {kind}", f"Place: {place} ({camera})", f"Time: {when}"]
    if description:
        lines.append(description)
    if link:
        lines.append(f"Open: {link}")
    lines.append(f"Reported by {by}." if by else "Please check the camera. The AI can be wrong.")
    return "\n".join(lines)
