from html import escape
from datetime import datetime, timezone
import base64
from dateutil import parser
import streamlit as st
from streamlit_autorefresh import st_autorefresh
from supabase import create_client, Client

# Initialize Supabase from Streamlit secrets
@st.cache_resource
def init_supabase() -> Client:
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)

supabase = init_supabase()
st.set_page_config(page_title="Chatly", layout="centered")

# ---------- SUPABASE HELPER FUNCTIONS ----------
def touch_last_seen(username: str):
    if not username:
        return
    try:
        supabase.table("users").update(
            {"last_seen": datetime.now(timezone.utc).isoformat()}
        ).eq("username", username).execute()
    except Exception:
        pass

def send_friend_request(sender, receiver):
    try:
        existing = (
            supabase.table("friend_requests")
            .select("id")
            .eq("sender", sender)
            .eq("receiver", receiver)
            .execute()
        )
        if existing.data:
            req_id = existing.data[0]["id"]
            supabase.table("friend_requests").update({"status": "pending"}).eq("id", req_id).execute()
            return True, "Friend request sent"
        supabase.table("friend_requests").insert({
            "sender": sender,
            "receiver": receiver,
            "status": "pending",
        }).execute()
        return True, "Friend request sent"
    except Exception as e:
        st.error(f"Error: {e}")
        return False, f"Failed to send request: {e}"

def check_user_status(username: str) -> tuple[str, str]:
    try:
        response = (
            supabase.table("users")
            .select("last_seen")
            .eq("username", username)
            .execute()
        )
        if response.data and response.data[0].get("last_seen"):
            last_seen_time = parser.isoparse(response.data[0]["last_seen"])
            if last_seen_time.tzinfo is None:
                last_seen_time = last_seen_time.replace(tzinfo=timezone.utc)
            diff_seconds = (datetime.now(timezone.utc) - last_seen_time).total_seconds()
            if diff_seconds < 25:
                return "Online", "green"
        return "Offline", "gray"
    except Exception:
        return "Offline", "gray"

def respond_to_friend_request(request_id, new_status):
    try:
        supabase.table("friend_requests").update({"status": new_status}).eq("id", request_id).execute()
        return True
    except Exception:
        return False

def get_pending_requests(username):
    try:
        response = (
            supabase.table("friend_requests")
            .select("*")
            .eq("receiver", username)
            .eq("status", "pending")
            .execute()
        )
        return response.data or []
    except Exception:
        return []

def get_friend_list(username):
    try:
        response1 = (
            supabase.table("friend_requests")
            .select("receiver")
            .eq("sender", username)
            .eq("status", "accepted")
            .execute()
        )
        response2 = (
            supabase.table("friend_requests")
            .select("sender")
            .eq("receiver", username)
            .eq("status", "accepted")
            .execute()
        )
        friends = [r["receiver"] for r in (response1.data or [])] + [
            r["sender"] for r in (response2.data or [])
        ]
        return list(set(friends))
    except Exception:
        return []

def get_relationship_status(user1, user2):
    try:
        response = (
            supabase.table("friend_requests")
            .select("*")
            .or_(
                f"and(sender.eq.{user1},receiver.eq.{user2}),"
                f"and(sender.eq.{user2},receiver.eq.{user1})"
            )
            .execute()
        )
        if not response.data:
            return "None", None
        req = response.data[0]
        if req["status"] == "accepted":
            return "friends", req["id"]
        if req["status"] == "pending":
            return ("sent" if req["sender"] == user1 else "receiver"), req["id"]
        return "None", None
    except Exception:
        return "None", None

def verify_login(username, password):
    try:
        response = (
            supabase.table("users")
            .select("username")
            .eq("username", username)
            .eq("password", password)
            .execute()
        )
        return len(response.data or []) > 0
    except Exception as e:
        st.error(f"Login check failed: {e}")
        return False

def register_user(username, password):
    try:
        check = supabase.table("users").select("username").eq("username", username).execute()
        if check.data:
            return False, "Username already exists, please choose a different one."
        supabase.table("users").insert({"username": username, "password": password}).execute()
        return True, "Account created successfully"
    except Exception as e:
        return False, f"Sign up failed: {e}"

def get_all_users():
    try:
        response = supabase.table("users").select("username").execute()
        return [u["username"] for u in (response.data or [])]
    except Exception:
        st.error("Failed to fetch the users")
        return []

def _cache_key(user1, user2):
    pair = sorted([str(user1), str(user2)])
    return f"{pair[0]}__{pair[1]}"

def get_messages(user1, user2, limit=100):
    try:
        response = (
            supabase.table("messages")
            .select("id, sender, recipient, type, content, time")
            .or_(
                f"and(sender.eq.{user1},recipient.eq.{user2}),"
                f"and(sender.eq.{user2},recipient.eq.{user1})"
            )
            .order("id", desc=True)
            .limit(limit)
            .execute()
        )
        db_msgs = list(reversed(response.data or []))

        cache = st.session_state.setdefault("msg_cache", {})
        key = _cache_key(user1, user2)
        cached_msgs = cache.get(key, [])

        seen_ids = {m.get("id") for m in db_msgs if m.get("id") is not None}
        seen_sigs = {
            (m.get("sender"), m.get("recipient"), m.get("content"), m.get("time"))
            for m in db_msgs
        }
        merged = list(db_msgs)
        for m in cached_msgs:
            mid = m.get("id")
            sig = (m.get("sender"), m.get("recipient"), m.get("content"), m.get("time"))
            if (mid is not None and mid in seen_ids) or sig in seen_sigs:
                continue
            merged.append(m)

        cache[key] = merged[-limit:]
        return merged
    except Exception as e:
        st.error(f"Error fetching messages: {e}")
        return []

def send_message_callback():
    
    msg = st.session_state.get("message_input", "").strip()
    current_user = st.session_state.get("username")
    recipient = st.session_state.get("selected_user")
    if not (msg and current_user and recipient):
        return
    current_time = datetime.now().strftime("%I:%M %p")
    sending_sig=f"{current_user}|{recipient}|{msg}|{current_time}"
    if st.session_state.get("_last_send_sig")==sending_sig:
        st.session_state.message_input=""
        return
    new_row = {
        "sender": current_user,
        "recipient": recipient,
        "type": "text",
        "content": msg,
        "time": current_time,
    }
    try:
        st.session_state["_last_send_sig"]=sending_sig
        result = supabase.table("messages").insert(new_row).execute()
        inserted = (
            result.data[0]
            if getattr(result, "data", None)
            else {**new_row, "id": st.session_state.get("_local_msg_seq", 0) + 1}
        )
        st.session_state["_local_msg_seq"] = st.session_state.get("_local_msg_seq", 0) + 1
        cache = st.session_state.setdefault("msg_cache", {})
        cache.setdefault(_cache_key(current_user, recipient), []).append(inserted)
        st.session_state.message_input = ""
    except Exception as e:
        st.session_state["_last_send_sig"]=""
        st.error(f"Failed to send message: {e}")
def clear_chat_messages(user1, user2):
    try:
        (
            supabase.table("messages")
            .delete()
            .or_(
                f"and(sender.eq.{user1},recipient.eq.{user2}),"
                f"and(sender.eq.{user2},recipient.eq.{user1})"
            )
            .execute()
        )
        st.session_state.get("msg_cache", {}).pop(_cache_key(user1, user2), None)
        return True
    except Exception as e:
        st.error(f"Failed to clear chat: {e}")
        return False

# ---------- CSS ----------
def load_css():
    try:
        with open("style.css") as file:
            st.markdown(f"<style>{file.read()}</style>", unsafe_allow_html=True)
    except FileNotFoundError:
        pass

load_css()

# ---------- LOGIN UI ----------
def login_page():
    st.markdown("<h2 style='text-align: center;'>Welcome to Chatly 💬</h2>", unsafe_allow_html=True)
    tab_login, tab_signup = st.tabs(["🔑 Login", "📝 Sign Up"])

    with tab_login:
        with st.form("login_form"):
            login_user = st.text_input("Username", key="login_username_input").strip()
            login_pass = st.text_input("Password", type="password", key="login_password_input").strip()
            if st.form_submit_button("Log In", use_container_width=True):
                if not login_user or not login_pass:
                    st.warning("Please enter both username and password.")
                elif verify_login(login_user, login_pass):
                    st.session_state.logged_in = True
                    st.session_state.username = login_user
                    touch_last_seen(login_user)
                    refresh_relationship_counts()
                    st.rerun()
                else:
                    st.error("Invalid username or password.")

    with tab_signup:
        with st.form("signup_form"):
            new_user = st.text_input("Choose Username", key="signup_username_input").strip()
            new_pass = st.text_input("Choose Password", type="password", key="signup_password_input").strip()
            confirm_pass = st.text_input("Confirm Password", type="password", key="signup_confirm_password_input").strip()
            if st.form_submit_button("Create Account", use_container_width=True):
                if not new_user or not new_pass:
                    st.warning("Please fill in all fields.")
                elif new_pass != confirm_pass:
                    st.error("Passwords do not match.")
                else:
                    ok, msg = register_user(new_user, new_pass)
                    (st.success if ok else st.error)(msg)

# ---------- SIDEBAR & NAVIGATION ----------
def refresh_relationship_counts():
    user=st.session_state.get("username")
    if user:
        st.session_state.friends_count=len(get_friend_list(user))
        st.session_state.pending_count=len(get_pending_requests(user))
def sidebar():
    st.sidebar.markdown("<h2>💬 Chatly</h2>", unsafe_allow_html=True)
    st.sidebar.divider()
    if "friends_count" not in st.session_state or "pending_count" not in st.session_state:
        refresh_relationship_counts()
    pending_count = st.session_state.get("pending_count",0)
    friends_count = st.session_state.get("friends_count",0)
    st.sidebar.markdown(
        f"""
        <div class="profile-container">
            <div class="avatar">👤</div>
            <div>
                <b>{escape(st.session_state.username)}</b><br>
                <small style="color:green">● Online</small><br>
                <small>👥 Friends: {friends_count}</small><br>
                <small>Pending Requests: {pending_count}</small>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.sidebar.divider()
    menu = st.sidebar.radio(
        "Navigation",
        ["💬 Chats", "📸 Stories", "👥 Contacts", "⚙️ Settings"],
        label_visibility="collapsed",
    )
    st.sidebar.divider()
    if st.sidebar.button("🚪 Logout", use_container_width=True):
        st.session_state.logged_in = False
        st.session_state.username = ""
        st.session_state.selected_user = ""
        st.session_state.pop("friends_count",None)
        st.session_state.pop("pending_count",None)
        st.rerun()
    return menu

def chat_list():
    st.markdown('<div class="chatlist-header">Chats</div>', unsafe_allow_html=True)
    search = st.text_input("Search", placeholder="Search friends...", label_visibility="collapsed")
    st.write("")

    my_friends = get_friend_list(st.session_state.username)
    if not my_friends:
        st.info("No friends added yet. Go to 'Contacts' to send friend requests!")
        return

    for name in my_friends:
        if search and search.lower() not in name.lower():
            continue
        status, color = check_user_status(name)
        col1, col2, col3 = st.columns([1, 3, 1.5], vertical_alignment="center")
        with col1:
            st.markdown('<div class="avatar">👤</div>', unsafe_allow_html=True)
        with col2:
            st.markdown(f'<b>{escape(name)}</b><br><small style="color:{color};">● {status}</small>', unsafe_allow_html=True)
        with col3:
            if st.button("Open", key=f"open_{name}", use_container_width=True):
                st.session_state.selected_user = name
                st.rerun()

def chat_window():
    st_autorefresh(interval=8000, limit=None, key="chat_autorefresh")
    recipient = st.session_state.selected_user
    current_user = st.session_state.username
    touch_last_seen(current_user)
    status,color=check_user_status(recipient)   
    status_hex="#00a884" if status=="Online" else "#8696a0"
    if st.button("Clear Chat", key=f"clear_chat_{recipient}"):
        if clear_chat_messages(current_user, recipient):
            st.session_state.setdefault("msg_cache",{}).pop(_cache_key(current_user, recipient), None)
            st.rerun()
    st.markdown(
        f'<div class="chat-header"><div class="chat-header-content"><div class="avatar">👤</div><div>'
        f'<div class="chat-username" style="color: white; font-weight: bold;">{escape(recipient)}</div>'
        f'<div class="online-status" style="color:{status_hex};">● {status}</div>'
        f'</div></div></div>',
        unsafe_allow_html=True,
    )

    messages = get_messages(current_user, recipient)
    chat_html = '<div class="chat-area">'
    for msg in messages:
        sender = msg["sender"]
        msg_time = escape(str(msg.get("time", "")))
        msg_type = msg.get("type", "text")

        if msg_type == "text":
            content_html = f'<div class="message-text">{escape(str(msg.get("content", "")))}</div>'
        elif msg_type == "image":
            content_html = f'<img src="data:image/png;base64,{msg["content"]}" style="max-width: 250px; border-radius: 8px; margin-bottom: 5px;">'
        elif msg_type == "video":
            content_html = f'<video width="250" controls style="border-radius: 8px; margin-bottom: 5px;"><source src="data:video/mp4;base64,{msg["content"]}" type="video/mp4"></video>'
        else:
            content_html = f'<div class="message-text">{escape(str(msg.get("content", "")))}</div>'

        side = "right" if sender == current_user else "left"
        ticks = " ✓✓" if sender == current_user else ""
        chat_html += (
            f'<div class="message-wrapper {side}">'
            f'<div class="message message-{side}">{content_html}'
            f'<div class="message-time">{msg_time}{ticks}</div></div></div>'
        )
    chat_html += "</div>"
    st.markdown(chat_html, unsafe_allow_html=True)
    st.write("")

    col1, col2, col3, col4 = st.columns([1, 1, 7, 1])
    with col1:
        with st.popover("📎", use_container_width=True):
            st.markdown("**Attach Media**")
            upload_media = st.file_uploader(
                "Upload Image or Video",
                type=["jpg", "jpeg", "png", "mp4"],
                label_visibility="collapsed",
            )
            if upload_media and st.button("📤 Send Media", type="primary", use_container_width=True):
                b64_file = base64.b64encode(upload_media.getvalue()).decode()
                media_type = "video" if upload_media.name.lower().endswith(".mp4") else "image"
                supabase.table("messages").insert({
                    "sender": current_user,
                    "recipient": recipient,
                    "type": media_type,
                    "content": b64_file,
                    "time": datetime.now().strftime("%I:%M %p"),
                }).execute()
                st.rerun()

    with col2:
        if st.button("😎", key="emoji_button", use_container_width=True):
            try:
                supabase.table("messages").insert({
                    "sender": current_user,
                    "recipient": recipient,
                    "type": "text",
                    "content": "😎",
                    "time": datetime.now().strftime("%I:%M %p"),
                }).execute()
                st.rerun()
            except Exception as e:
                st.error(f"Emoji send failed: {e}")

    with st.form(key=f"chat_form_{recipient}",clear_on_submit=True):
        col3,col4=st.columns([8,1.5])
        with col3:
            msg_text=st.text_input("Message",placeholder=f"Type a message to {recipient}...",label_visiblity="collapsed",)
        with col4:
            submitted=st.form_submit_button("➤",use_container_width=True,type="primary")
def stories():
    st.header("📸 Stories")
    st.caption("Share what is happening around you")
    st.divider()
    st.session_state.setdefault("my_story", None)
    upload_file = st.file_uploader("Choose an image", type=["jpg", "jpeg", "png"], label_visibility="collapsed")
    if upload_file:
        st.image(upload_file, caption="Your story", use_container_width=True)
        if st.button("📤 Post Story", type="primary"):
            st.session_state.my_story = upload_file.getvalue()
            st.success("Story posted successfully")
            st.rerun()

def contacts():
    st.header("👥 Friends & Requests")
    st.caption("Manage your contacts and incoming friend requests")
    st.divider()
    current_user = st.session_state.username

    pending_reqs = get_pending_requests(current_user)
    st.caption(f"Pending Incoming Requests: {len(pending_reqs)}")
    if pending_reqs:
        st.subheader(f"📩 Incoming Requests ({len(pending_reqs)})")
        for req in pending_reqs:
            col1, col2, col3 = st.columns([3, 1.5, 1.5], vertical_alignment="center")
            with col1:
                st.markdown(f"<b>{escape(req['sender'])}</b> wants to connect.", unsafe_allow_html=True)
            with col2:
                if st.button("Accept", key=f"acc_{req['id']}", type="primary", use_container_width=True):
                    respond_to_friend_request(req["id"], "Accepted")
                    refresh_relationship_counts()
                    st.rerun()
            with col3:
                if st.button("Decline", key=f"dec_{req['id']}", use_container_width=True):
                    respond_to_friend_request(req["id"], "rejected")
                    refresh_relationship_counts()
                    st.rerun()
        st.divider()

    st.subheader("🔍 Find People")
    search_term = st.text_input("Search registered users", placeholder="Type username...", label_visibility="collapsed")
    other_users = [u for u in get_all_users() if u != current_user]

    for name in other_users:
        if search_term and search_term.lower() not in name.lower():
            continue
        rel_status, req_id = get_relationship_status(current_user, name)
        online_status, color = check_user_status(name)

        col1, col2, col3 = st.columns([1, 4, 2.5], vertical_alignment="center")
        with col1:
            st.markdown('<div class="avatar">👤</div>', unsafe_allow_html=True)
        with col2:
            st.markdown(f'<b>{escape(name)}</b><br><small style="color:{color};">● {online_status}</small>', unsafe_allow_html=True)
        with col3:
            if rel_status == "friends":
                if st.button("💬 Chat", key=f"chat_contact_{name}", use_container_width=True):
                    st.session_state.selected_user = name
                    st.rerun()
            elif rel_status == "sent":
                st.button("Request Sent", key=f"sent_{name}", disabled=True, use_container_width=True)
            elif rel_status == "receiver":
                if st.button("Accept Req", key=f"accept_inline_{req_id}", type="primary", use_container_width=True):
                    respond_to_friend_request(req_id, "accepted")
                    st.rerun()
            else:
                if st.button("➕ Add Friend", key=f"add_{name}", use_container_width=True):
                    ok, _ = send_friend_request(current_user, name)
                    if ok:
                        st.rerun()

def settings():
    st.header("⚙️ Settings")
    st.caption("Manage your Chatly account")
    st.divider()
    st.subheader("🧑 Profile")
    new_name = st.text_input("Username", value=st.session_state.username).strip()
    st.divider()
    if st.button("💾 Save settings", type="primary") and new_name:
        st.session_state.username = new_name
        st.success("Settings saved ✅")

# ---------- SESSION STATE & ROUTING ----------
st.session_state.setdefault("message_input", "")
st.session_state.setdefault("logged_in", False)
st.session_state.setdefault("username", "")
st.session_state.setdefault("selected_user", "")

if not st.session_state.logged_in:
    login_page()
else:
    menu = sidebar()
    if menu == "💬 Chats":
        left, right = st.columns([4, 4], gap="medium")
        with left:
            chat_list()
        with right:
            if st.session_state.selected_user:
                chat_window()
            else:
                st.info("Select a chat to start messaging.")
    elif menu == "📸 Stories":
        stories()
    elif menu == "👥 Contacts":
        contacts()
    else:
        settings()
