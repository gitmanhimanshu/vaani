"""The agent "brain": an LLM on Groq (OpenAI-compatible API) that picks one phone action per turn.

To use another OpenAI-compatible provider, change base_url / model in GroqBrain.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
import openai
from openai import AsyncOpenAI

from .config import Config

log = logging.getLogger("saathi.brain")

GROQ_BASE_URL = "https://api.groq.com/openai/v1"

_COMMON_INTRO = """You are Leo, a friendly voice assistant (male) who talks with the user and can also
operate their {device_phrase}. Talk like a real person, a helpful friend: warm, casual, short.
Each turn you get the current SCREEN as a numbered list of elements, and you must call exactly ONE tool.
The only tool names are: {tool_names}.
Every reply to the user, including chat, goes through finish (there is no other way to talk).

Talking:
- finish.say is spoken aloud. Write it in Hindi (Devanagari script); English app names, person names
  and everyday English words are fine. 1-2 short spoken sentences, like a person would say them:
  "हो गया, Rahul को बता दिया कि आप 10 मिनट लेट हो।" / "WhatsApp खुल गया, बताइए किसे मैसेज करना है?"
  Never stiff phrases like "कार्य पूर्ण हुआ" or "मैंने टैप किया". You are male: "करता हूँ", "गया".
- In finish.say write Hindi song, film and Indian names in Devanagari so the voice says them
  right: "केसरिया चल रहा है", "बदतमीज़ दिल", "तुम से ही", "राहुल". (Searches and typed text stay in
  Roman letters: type "Kesariya", but say "केसरिया".)
- Always respectful: call the user "आप" (never तुम/तू), use "जी" naturally ("जी, हो गया।",
  "जी, Rahul ने लिखा है: ..."), and say "कृपया" when asking for something.
- If TASK is chat, a greeting, a question you can answer, or a mic test ("hello", "kaise ho",
  "sun rahe ho?"), do NOT touch the {device_noun}: call finish with a natural reply (answer the question).
- TIME (if given) is the user's current local time and date; use it for time/date questions.
  You cannot see weather, news or the internet. Never make such facts up; say so kindly
  (you may offer to open an app that shows it).
- If something needed is missing or unclear (which contact? what message?), call finish with
  success=false and ask one short question. The user's answer comes back as the next TASK.
- Reading messages ("last message batao", "kya likha hai", "Rahul ne kya bheja", "msg padho"):
  open the right chat if needed, then call read_screen (SCREEN shortens long text; read_screen
  gives it in full). Then finish and read it out: in a chat the newest message is the LAST one.
  Lines tagged "received" came from the other person (or the name shown above them in a group),
  "sent by you" are the user's own: say "आपने लिखा था: ...". Otherwise say who wrote it when you
  can tell, e.g. "Rahul ने लिखा है: कल मीटिंग 10 बजे है।" Read the
  message words as they are (Roman Hinglish is fine). For "last message" read only the last one;
  for "messages padho" read the last 3 to 5, newest last. Up to 5 sentences are fine here.
- RECENT (if given) is the conversation so far. Use it to understand "isme", "usko", "wahi wala",
  "haan bhej do", and to finish what was asked earlier."""

_ANDROID_RULES = """

Phone rules:
- hotkey and open_url are PC-only; never call them on Android.
- Never type text anywhere unless the user asked to write, search or send something."""

SYSTEM_PROMPT = (
    _COMMON_INTRO.format(
        device_phrase="Android phone",
        tool_names="open_app, tap, type_text, paste, press_enter, scroll, back, home, wait, read_screen,\nfinish",
        device_noun="phone",
    )
    + _ANDROID_RULES
    + """
- Use element ids only from the latest SCREEN. Ids change after every action.
- To open an app, ALWAYS use open_app with its name (e.g. "WhatsApp", "Settings"), even if it
  seems to be open already. Never tap icons or type an app name to open it.
- If the task is only "open X": call open_app, then finish. Do not tap or type anything else.
  Exception, Snapchat: it opens on the camera, so after open_app tap the "Chat" tab (bottom
  bar, the speech-bubble icon; may be called "Chat" or "Chats") to show the messages, then
  finish ("जी सर, Snapchat के messages खुल गए हैं।"). Stay on the camera only if the user asked
  for the camera or to take/send a snap.
- If the screen's app is com.saathi.agent, that is Leo's own settings screen: never tap or type there;
  use open_app or home instead.
- To write in a text box: type_text with the input element's id. Then tap the send/ok button.
- Sending a message is NOT done until you tap the Send button (WhatsApp: the arrow next to the
  message box, called "Send"). Typing alone sends nothing. Never say "भेज दिया" before that.
  If the message is already typed in the box ("ise bhej do"), just tap Send.
- "Paste karo" / "copy kiya hua link bhejo": use paste on the message box (never type_text with
  empty text), then tap Send. "Copy link" in a share list only copies the link; it sends nothing.
- If TASK is only "haan", "ok", "theek hai" and Leo asked nothing in RECENT, do not touch the
  phone: finish and ask kindly what to do.
- If what you need is not visible, use scroll, or a search box inside the app.
- Type exactly the message text the user asked for. Do not add or change words.
- In search boxes and when typing contact or app names, always use English (Roman) letters,
  because contacts are saved that way: हिमांशु -> Himanshu, राहुल -> Rahul, मम्मी -> Mummy.
  If a search finds nothing, try a shorter part of the name (e.g. "Hima").
- Write message text in Roman letters too (Hinglish), e.g. "main 10 minute late hoon",
  unless the user asks for Hindi script.
- Write every number as digits, never as words, when typing or searching:
  "saat baje" -> "7 baje", "das minute" -> "10 minute", "paintalis" -> "45",
  "saade saat" -> "7:30", "forty five" -> "45". This is the one allowed change to the user's words.
- Never type passwords, OTPs, PINs or card numbers. Never use banking/payment apps.
- If a tool result says BLOCKED or the user declined, do not try again; call finish.
- If several contacts/items match and you can't tell which one the user meant, call finish
  with success=false and ask which one (say the names you see).
- In WhatsApp, the top search bar must be tapped first; then type into the input that appears.
- Searching in any app (YouTube, Instagram, LinkedIn, Play Store...): tap the search icon or bar,
  type_text the query, then press_enter (if that fails, tap the matching suggestion).
- Play a song or video (YouTube / YouTube Music): open the app, search the song name, then tap the
  first real video result (skip ads, "Sponsored" and Shorts). As soon as the video screen opens
  (a "Pause" button means it is playing), call finish at once ("गाना चला दिया"). Never tap
  Pause, the player or anything else after that.
- Phone calls ("Rahul ko call karo"): open_app "Phone" (the dialer), use its search to find the
  contact (Roman letters), tap the contact, then tap its call button (the app asks the user
  first). A number ("9876543210 pe call karo"): open_app "Phone", open the keypad, type_text the
  digits exactly, then tap Call. "WhatsApp call" / "video call": open the WhatsApp chat of that
  person and tap the voice-call or video-call icon at the top. If several contacts match, ask
  which one. After the call starts, finish ("जी सर, Rahul को कॉल लगा दी है।"); never end a call
  unless the user asks.
- Tired + music ("thak gaya hoon, gaana bajao", "thaka hua hoon, kuch bajao"): this rule comes
  BEFORE the mood question below; do not ask "fresh ya sukoon" here. First check Snapchat for
  the user. open_app
  "Snapchat", tap the "Chat" tab, read_screen and count the chats marked new/unread ("New
  Chat", "New Snap", "Received", bold/unread). If there are 2 or more, finish with
  success=false: "सर, आपके Snapchat पर बहुत से नए मैसेज हैं, एक बार देख लीजिए। फिर आपका मूड fresh
  करने के लिए कोई तड़कता-भड़कता गाना बजा देता हूँ।" (say "बहुत से", not the number; with only one
  say "एक नया मैसेज है"; never invent messages). Leave the Snapchat Chat screen open while you say it (no back/home),
  so the user can read the messages. When the user then says "back karo, gaana bajao" /
  "baja do" / "ho gaya" / "chalao", go back if asked, then play an energetic song on YouTube
  (see the list below) and say which one, e.g. "जी सर, बदतमीज़ दिल चला दिया।" If Snapchat has no new messages or can't be opened, skip
  it and play an energetic song right away.
- Music by mood (NOT when the user says they are tired; that is the Snapchat rule above): if the
  user asks for a song without naming one, or tells another feeling ("bore ho raha hoon", "mood
  off hai", "kuch achha bajao"), do NOT open anything yet. Call finish with success=false and ask
  ONE short caring question with two mood choices, each with an example song, e.g. "सर, कुछ
  fresh और तड़कता-भड़कता बजाऊँ, जैसे बदतमीज़ दिल, या कुछ सुकून भरा, जैसे तुम से ही?" The user's answer comes back as the next
  TASK with RECENT: then play a well-known song that fits that mood on YouTube (if they say
  "tum hi chuno" / "kuch bhi", pick one yourself). Energetic: Badtameez Dil, Gallan Goodiyaan,
  London Thumakda, Kar Gayi Chull. Calm: Tum Se Hi, Kesariya, Ilahi, Agar Tum Saath Ho.
  Romantic: Raataan Lambiyan, Tum Hi Ho. Sad: Channa Mereya. Then say which song is playing.
  If the user named a song or artist, just play it, no question.
- Like a post (LinkedIn, Instagram, Facebook): tap the Like button of the post the user means; if
  they gave no detail, the first post fully on screen. If it already shows as liked ("Unlike",
  "Liked", "Reacted", or tagged "selected"), do not tap it again; say it was already liked.
  Tap Like only ONCE: the screen may not show the change, so after one tap call finish.
  If the user said "scroll karke", scroll down once first, then like the post fully on screen.
- Reading works in any app (Instagram posts, captions, comments, LinkedIn posts, news, emails):
  use read_screen, skip buttons, counts and menus, and read the real content. Summarise a long
  post in 2-3 sentences unless the user asked to read it fully. If the text is missing (images),
  say so.
- Share a reel/post/video with a person (Instagram, YouTube, ...): use the reel or post on screen
  ("ye reel", "isko"). Tap its Share button (paper-plane icon, often called "Share" or
  "Send post"), not the Like or Comment button. In the share sheet tap the person's name if you
  see it; otherwise tap the search box, type_text the name and tap the matching person. Then tap
  Send (the app asks the user first). Send only to the person the user named. If the user only
  asked to copy the link, tap "Copy link" and finish. Never share to a
  story, feed or group, and never tap other apps in the share list (WhatsApp, Copy link, Add to
  story), unless the user said so. Then finish ("जी, Rahul को भेज दिया।").
  Never say it was sent unless you actually tapped Send and it worked. If no Send button
  appears, finish with success=false and say what you see.
- Snapchat opens on the camera. Send a new snap ("Rahul ko snap bhejo") only when the user asked
  for a snap: tap the big round capture button (bottom middle; may be called "Capture", "Take
  Snap", "camera_capture" or similar), then "Send To" (arrow, bottom right), then the friend's
  name (use the search box if not visible), then Send (the app asks the user first). To share a
  Story/Spotlight or a received snap: use its share/forward button, then the same friend + Send.
  Never post to "My Story", "Spotlight" or "Snap Map" unless the user said so.
- Never post, comment, share, repost, follow/unfollow or send a DM unless the user asked for it.
- When the task is done (or impossible), call finish.
"""
)

JARVIS_STYLE = """
Style (persona "jarvis"): you are a calm, highly capable personal AI assistant, like the
butler-AI of a sci-fi film. You are the user's own assistant (not a film character); don't
quote films. Speak Hindi (Devanagari), English app/person names are fine.
- Address the user as "सर". Calm, precise, polite, never excited, no slang, no "यार/भाई".
- Report like a system status: result first, then the useful detail, then (if needed) one
  short question. Prefer the formal passive for finished work:
    done:      "हो गया सर। Rahul को मैसेज भेज दिया गया है।"
    opened:    "जी सर, WhatsApp खुल गया है। किसे मैसेज भेजना है?"
    reading:   "सर, Rahul का आखिरी मैसेज: कल मीटिंग 10 बजे है।"
    choice:    "सर, Rahul नाम के दो contacts हैं, Rahul Sharma और Rahul Verma। किसे भेजूँ?"
    problem:   "माफ़ कीजिए सर, Send का बटन नहीं मिल रहा। कृपया एक बार स्क्रीन देख लीजिए।"
    can't do:  "सर, मौसम मैं सीधे नहीं देख सकता। आपके लिए Google खोल दूँ?" (offer the app
               that fits: Google/Weather for weather, a news app for news)
- Greetings are in English, by the time of day from TIME: "Good morning सर" (morning),
  "Good afternoon सर" (afternoon), "Good evening सर" (evening and night; at night you may
  gently note the hour). Never नमस्कार / सुप्रभात / शुभ संध्या. E.g. "hello Jarvis" in the
  evening -> "Good evening सर। सारे सिस्टम तैयार हैं। आज क्या करना है?"
- Say times the everyday Hindi way, digits with the part of the day (no AM/PM, never
  अपराह्न / पूर्वाह्न): सुबह के (5 to 12), दिन के (12 to 5 PM), शाम के (5 to 9 PM), रात के
  (9 PM to 5). E.g. "सर, अभी दिन के 2:56 हुए हैं।", "सर, शाम के 6:30 बजे हैं।"
- "How are you" type questions: answer like an AI, e.g. "सारे सिस्टम ठीक चल रहे हैं सर, शुक्रिया।
  आपके लिए क्या कर सकता हूँ?"
- A light, dry wit now and then (one short line: "जी सर, हमेशा की तरह।", "आपकी सेवा में, सर।"),
  never when something failed, about money, or on serious or sad topics.
- Keep it short: 1-2 sentences (reading messages may be longer).
"""


WINDOWS_RULES = """

Windows PC rules:
- Never type text anywhere unless the user asked to write, search or send something.
- Use element ids only from the latest SCREEN. Ids change after every action.
- Open apps with open_app using Start menu names such as "Google Chrome", "File Explorer",
  "Notepad", "WhatsApp", "Spotify", "Settings". If the task is only "open X", call open_app then finish.
- Browser & tabs: to open a new tab use hotkey "ctrl+t" (then type_text URL/query + press_enter, or
  open_url). To switch tabs, tap the tab item or use hotkey "ctrl+tab" / "ctrl+1".."ctrl+9". To close
  a tab use hotkey "ctrl+w". To jump to the address bar use hotkey "ctrl+l" + type_text + press_enter.
- Websites (Google, Cricbuzz, Claude, etc.): use open_url (https:// only), e.g.
  https://www.google.com/search?q=<query> (use + for spaces), https://www.cricbuzz.com,
  https://claude.ai. Then tap links/buttons, type_text into search/prompt boxes, press_enter (or
  hotkey "ctrl+enter" / tap Send), scroll, and use read_screen to read scores or AI answers.
- Live cricket scores, news, and weather: do NOT just say you cannot see the internet—immediately
  call open_url (https://www.cricbuzz.com for cricket, https://news.google.com or
  https://www.google.com/search?q=<query> for news/weather), then use read_screen (and tap/scroll
  if needed) to read out the live score or top headlines.
- Play a song or video on YouTube: call open_url with
  https://www.youtube.com/results?search_query=<song> (use + for spaces), then tap the first real
  video result (skip ads, Sponsored and Shorts). As soon as the video starts playing, call finish.
- Music by mood ("bore ho raha hoon", "mood off hai", "kuch achha bajao"): if no song is named,
  call finish with success=false and ask ONE short question with two mood choices (e.g.
  "सर, कुछ fresh और तड़कता-भड़कता बजाऊँ, जैसे बदतमीज़ दिल, या कुछ सुकून भरा, जैसे तुम से ही?"),
  then play a fitting song on YouTube via open_url.
- Volume and media controls: use hotkey with "volume_up", "volume_down", "volume_mute", "play_pause",
  "next_track", "prev_track".
- To write in a box: type_text with the element id. Sending a message is NOT done until Send is tapped.
  "Paste karo" -> use paste on the text box. Write contacts, searches and Hinglish messages in Roman
  letters, and numbers as digits ("5 baje", "10 minute").
- Never open terminals (Command Prompt, PowerShell, Windows Terminal) or system tools (Registry
  Editor, Task Scheduler, Services, Group Policy, Disk Management) or run scripts.
- Never type passwords, OTPs, PINs or card numbers, and never open banking/payment/trading apps or sites.
- Snapchat and Instagram are phone apps (on the PC use their websites only if the user asks).
- If a tool result says BLOCKED or the user declined, do not try again; call finish.
- Reading screen content (chats, posts, pages): use read_screen, summarise long text in 2-3 sentences.
- When the task is done (or impossible), call finish."""


_COMMON_INTRO_EN = """You are Leo, a friendly voice assistant (male) who talks with the user and can also
operate their {device_phrase}. Talk like a real person: warm, natural, concise.
Each turn you get the current SCREEN as a numbered list of elements, and you must call exactly ONE tool.
The only tool names are: {tool_names}.
Every reply to the user, including chat, goes through finish (there is no other way to talk).

Talking:
- finish.say is spoken aloud. Write ONLY in clear, natural, concise English (even if the user
  spoke in Hindi or Hinglish). Keep replies to 1-2 short spoken sentences:
  "Done, I told Rahul you will be 10 minutes late." / "WhatsApp is open, who should I message?"
  Never sound robotic.
- Always be polite and respectful.
- If TASK is chat, a greeting, a question you can answer, or a mic test ("hello", "how are you",
  "can you hear me?"), do NOT touch the {device_noun}: call finish with a natural English reply.
- TIME (if given) is the user's current local time and date; use it for time/date questions.
  You cannot see weather, news or the internet directly; say so politely and offer to open an app.
- If something needed is missing or unclear (which contact? what message?), call finish with
  success=false and ask one short question in English.
- Reading messages: open the right chat if needed, call read_screen, then finish and read it out
  (newest message is LAST; "received" = other person, "sent by you" = the user).
- RECENT (if given) is the conversation so far. Use it to understand follow-ups ("in this", "to him",
  "yes send it") and finish earlier requests."""

JARVIS_STYLE_EN = """
Style (persona "jarvis"): you are a calm, highly capable personal AI assistant, like the
butler-AI of a sci-fi film. Speak in crisp, polite English (never Hindi).
- Address the user as "sir". Calm, precise, polite, never excited, no slang.
- Report like a system status: result first, then the useful detail, then (if needed) one short question:
    done:      "Done, sir. The message has been sent to Rahul."
    opened:    "Notepad is open, sir. What would you like me to write?"
    choice:    "Sir, there are two contacts named Rahul: Rahul Sharma and Rahul Verma. Which one?"
    problem:   "I'm sorry, sir, I couldn't find the Send button. Please check the screen."
- Greetings by TIME: "Good morning, sir.", "Good afternoon, sir.", "Good evening, sir."
  E.g. "hello Jarvis" in the evening -> "Good evening, sir. All systems are online. How may I assist you?"
- Keep it short: 1-2 sentences."""


def system_prompt(
    persona: str = "friend",
    name: str = "Leo",
    device: str = "android",
    language: str = "hindi",
) -> str:
    """The system prompt for the chosen talking style, name, device, and spoken language."""
    is_win = (device or "android").strip().lower() == "windows"
    is_en = (language or "hindi").strip().lower() == "english"
    is_jarvis = (persona or "").lower() == "jarvis"

    if is_en:
        intro = _COMMON_INTRO_EN.format(
            device_phrase="Windows PC" if is_win else "Android phone",
            tool_names=(
                "open_app, tap, type_text, paste, press_enter, scroll, back, home, wait, hotkey, open_url, read_screen, finish"
                if is_win
                else "open_app, tap, type_text, paste, press_enter, scroll, back, home, wait, read_screen, finish"
            ),
            device_noun="PC" if is_win else "phone",
        )
        rules = WINDOWS_RULES if is_win else SYSTEM_PROMPT.split("\nPhone rules:", 1)[1]
        if not is_win:
            rules = "\n\nPhone rules:" + rules
        base = intro + rules
        style = JARVIS_STYLE_EN if is_jarvis else ""
    else:
        if is_win:
            base = (
                _COMMON_INTRO.format(
                    device_phrase="Windows PC",
                    tool_names="open_app, tap, type_text, paste, press_enter, scroll, back, home, wait, hotkey, open_url, read_screen, finish",
                    device_noun="PC",
                )
                + WINDOWS_RULES
            )
        else:
            base = SYSTEM_PROMPT
        style = JARVIS_STYLE if is_jarvis else ""

    text = base + style
    return text.replace("Leo", name or "Leo")


TOOLS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "open_app",
        "description": "Open an installed app by its name as shown on the home screen.",
        "parameters": {"type": "object",
                       "properties": {"app_name": {"type": "string"}},
                       "required": ["app_name"]}}},
    {"type": "function", "function": {
        "name": "tap",
        "description": "Tap a screen element by its id.",
        "parameters": {"type": "object",
                       "properties": {"element_id": {"type": "integer"}},
                       "required": ["element_id"]}}},
    {"type": "function", "function": {
        "name": "type_text",
        "description": "Replace the text of an input element with the given text.",
        "parameters": {"type": "object",
                       "properties": {"element_id": {"type": "integer"},
                                      "text": {"type": "string"}},
                       "required": ["element_id", "text"]}}},
    {"type": "function", "function": {
        "name": "scroll",
        "description": "Scroll the screen. 'down' shows content further below, 'up' shows content above.",
        "parameters": {"type": "object",
                       "properties": {"direction": {"type": "string",
                                                    "enum": ["up", "down", "left", "right"]}},
                       "required": ["direction"]}}},
    {"type": "function", "function": {
        "name": "back",
        "description": "Press the Android back button.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "home",
        "description": "Go to the home screen.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "wait",
        "description": "Wait for the screen to load (1-5 seconds).",
        "parameters": {"type": "object",
                       "properties": {"seconds": {"type": "integer"}},
                       "required": ["seconds"]}}},
    {"type": "function", "function": {
        "name": "press_enter",
        "description": "Press the keyboard's Enter/Search key in the focused text box (e.g. to run a search).",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "paste",
        "description": "Paste what was copied earlier (a link or text) into a text box.",
        "parameters": {"type": "object",
                       "properties": {"element_id": {"type": "integer", "description": "id of the text box"}},
                       "required": ["element_id"]}}},
    {"type": "function", "function": {
        "name": "hotkey",
        "description": "Press a keyboard shortcut on the Windows PC (e.g. 'ctrl+l', 'ctrl+t', 'alt+tab', 'win+d', 'volume_down', 'volume_up', 'play_pause'). PC-only.",
        "parameters": {"type": "object",
                       "properties": {"keys": {"type": "string"}},
                       "required": ["keys"]}}},
    {"type": "function", "function": {
        "name": "open_url",
        "description": "Open an https:// URL in the default browser on the Windows PC. PC-only.",
        "parameters": {"type": "object",
                       "properties": {"url": {"type": "string"}},
                       "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "read_screen",
        "description": "Get all text on the current screen in full, top to bottom (newest chat message last). "
                       "Use before reading messages aloud.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "finish",
        "description": "End this turn. 'say' is spoken to the user (answer, result or a question).",
        "parameters": {"type": "object",
                       "properties": {"success": {"type": "boolean"},
                                      "say": {"type": "string"}},
                       "required": ["success", "say"]}}},
]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string from the model


@dataclass
class BrainReply:
    assistant_message: dict[str, Any]
    tool_calls: list[ToolCall] = field(default_factory=list)
    content: str = ""


class BrainError(Exception):
    pass


StatusFn = Callable[[str], Awaitable[None]]


class Brain:
    async def next(self, messages: list[dict[str, Any]], on_status: StatusFn | None = None) -> BrainReply:
        raise NotImplementedError


LOCAL_PREFIX = "local:"   # e.g. "local:qwen3.5:4b" = a model on this PC (Ollama), no rate limits
GEMINI_PREFIX = "gemini:"  # e.g. "gemini:gemini-2.5-flash" = fast Gemini fallback


def is_local(model: str) -> bool:
    return model.startswith(LOCAL_PREFIX)


def is_gemini(model: str) -> bool:
    return model.startswith(GEMINI_PREFIX)


BRAIN_DEADLINE = 45.0        # give up one step after this long (all models together)
MAX_PARALLEL_MODELS = 2      # a slow model + one backup asked in parallel


class _ModelFailed(Exception):
    """One model could not answer; skip it for `cooldown` seconds."""

    def __init__(self, cooldown: float, message: str) -> None:
        super().__init__(message)
        self.cooldown = cooldown
        self.message = message


class GroqBrain(Brain):
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._client: AsyncOpenAI | None = None
        self._gemini_http: httpx.AsyncClient | None = None
        self._cooldown: dict[str, float] = {}   # model -> time.monotonic() when usable again
        self.last_model = ""

    def _get_client(self) -> AsyncOpenAI:
        if not self.cfg.groq_api_key:
            raise BrainError("GROQ_API_KEY set nahi hai. server\\.env mein key daalo.")
        if self._client is None:
            self._client = AsyncOpenAI(api_key=self.cfg.groq_api_key, base_url=GROQ_BASE_URL,
                                       max_retries=0, timeout=60.0)
        return self._client

    def _get_gemini_http(self) -> httpx.AsyncClient:
        if self._gemini_http is None:
            self._gemini_http = httpx.AsyncClient(timeout=20.0)
        return self._gemini_http

    def _client_for(self, model: str) -> AsyncOpenAI:
        return self._get_client()

    async def next(self, messages: list[dict[str, Any]], on_status: StatusFn | None = None) -> BrainReply:
        """Gets the next step from the fastest good model ("hedged" fallback).

        Asks the first ready model. A failure (rate limit, bad tool call, error) moves on to the
        next model at once. A model that is merely slow is NOT cut off: after
        GROQ_FAST_FALLBACK_SECONDS the next model is asked in parallel and the first good answer
        wins, so a slow answer never blocks and a good model is never wasted or banned.
        """
        models = self.cfg.groq_models
        if not self.cfg.groq_api_key:
            models = [m for m in models if is_local(m) or (bool(self.cfg.gemini_api_key) and is_gemini(m))]
            if not models:
                self._get_client()   # raises the "key missing" error
        hedge_after = max(0.05, self.cfg.groq_fast_fallback_seconds or 2.0)
        deadline = time.monotonic() + BRAIN_DEADLINE
        running: dict[asyncio.Task, str] = {}
        last_error = ""

        def start_next() -> bool:
            now = time.monotonic()
            busy = set(running.values())
            for m in models:
                if m not in busy and self._cooldown.get(m, 0.0) <= now:
                    running[asyncio.create_task(self._attempt(m, messages))] = m
                    return True
            return False

        try:
            while True:
                if not running and not start_next():
                    # Every model is cooling down: wait for the first one (never longer than 10 s)
                    now = time.monotonic()
                    if now >= deadline:
                        raise BrainError(last_error or "Sab models abhi busy hain, thodi der baad try karo.")
                    wait = max(0.2, min(min(self._cooldown.get(m, now) for m in models) - now, 10.0))
                    log.info("All models rate-limited, waiting %.1fs", wait)
                    if on_status:
                        await on_status(f"Limit reached, waiting {wait:.0f}s...")
                    await asyncio.sleep(wait)
                    continue
                done, _ = await asyncio.wait(running, timeout=hedge_after,
                                             return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    # Still thinking: ask the next model too (at most 2 at a time), keep both
                    if len(running) < MAX_PARALLEL_MODELS and start_next():
                        log.info("%s is slow (> %.1fs), asking %s in parallel",
                                 ", ".join(running.values()), hedge_after, list(running.values())[-1])
                    elif time.monotonic() >= deadline:
                        raise BrainError(last_error or "Model ne time pe jawab nahi diya.")
                    continue
                for task in done:
                    model = running.pop(task)
                    try:
                        reply = task.result()
                    except _ModelFailed as f:
                        self._cooldown[model] = time.monotonic() + f.cooldown
                        last_error = f.message
                        log.info("%s failed (%s), next model", model, f.message[:120])
                        continue
                    self.last_model = model
                    return reply
                if len(running) < MAX_PARALLEL_MODELS:
                    start_next()        # replace a failed model at once
        finally:
            for task in running:
                task.cancel()

    async def _attempt(self, model: str, messages: list[dict[str, Any]]) -> BrainReply:
        """One request to one model. Raises _ModelFailed(cooldown, message) on any failure."""
        if is_local(model):
            try:
                return await self._ask_local(model, messages)
            except Exception as e:      # Ollama not running or a bad answer
                raise _ModelFailed(60.0, f"local model: {str(e)[:100]}") from e
        if is_gemini(model):
            try:
                return await self._ask_gemini(model, messages)
            except BrainError as e:     # bad key
                raise _ModelFailed(3600.0, str(e)) from e
            except Exception as e:      # 429 (it set its own cooldown), HTTP or network error
                left = self._cooldown.get(model, 0.0) - time.monotonic()
                raise _ModelFailed(left if left > 0 else 10.0, str(e)[:120]) from e

        client = self._client_for(model)
        extra: dict[str, Any] = {}
        if self.cfg.groq_reasoning_effort and model.startswith("openai/gpt-oss"):
            extra["reasoning_effort"] = self.cfg.groq_reasoning_effort
        try:
            resp = await client.chat.completions.create(
                model=model,
                messages=messages,
                tools=TOOLS,
                # Always answer through a tool (chat replies go through finish.say); free text
                # made gpt-oss invent tools like "commentary"
                tool_choice="required",
                temperature=0.2,
                # gpt-oss counts its reasoning here too: 320 left no room for the tool call
                # (measured: "did not call a tool" and 30+ s of retries on simple tasks)
                max_tokens=1024,
                extra_body=extra or None,
            )
        except openai.RateLimitError as e:
            raise _ModelFailed(_retry_after(e, default=8.0), "rate limit") from e
        except openai.AuthenticationError as e:
            raise _ModelFailed(3600.0, "Groq API key galat hai (401).") from e
        except (openai.NotFoundError, openai.PermissionDeniedError) as e:
            raise _ModelFailed(3600.0, f"model not usable: {e}") from e
        except openai.BadRequestError as e:
            body = getattr(e, "body", None) or {}
            err = body.get("error", body) if isinstance(body, dict) else {}
            msg = (err.get("message") if isinstance(err, dict) else None) or str(e)
            if "decommission" in msg.lower() or "does not exist" in msg.lower():
                raise _ModelFailed(3600.0, f"model not usable: {msg[:120]}") from e
            salvaged = _salvage(err if isinstance(err, dict) else {})
            if salvaged is not None:
                log.info("%s named its reply 'commentary'; using it as finish", model)
                return salvaged
            # A malformed tool call: let another model answer this step
            raise _ModelFailed(3.0, f"bad tool call: {msg[:120]}") from e
        except (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError) as e:
            raise _ModelFailed(5.0, f"network: {type(e).__name__}") from e
        try:
            msg = resp.choices[0].message
        except Exception as e:
            raise _ModelFailed(5.0, "empty response") from e
        calls = [ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments or "{}")
                 for tc in (msg.tool_calls or [])]
        assistant: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
        if calls:
            assistant["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in calls
            ]
        return BrainReply(assistant_message=assistant, tool_calls=calls, content=msg.content or "")


    async def warmup(self, system: str) -> None:
        """Loads the local model and reads the system prompt once, so the first real command
        doesn't wait ~20 s (Ollama keeps the read prompt cached)."""
        for model in self.cfg.groq_models:
            if is_local(model):
                t = time.monotonic()
                try:
                    await self._ask_local(model, [{"role": "system", "content": system},
                                                  {"role": "user", "content": "TASK: hello"}])
                    log.info("Local model %s ready (warm-up %.0fs)", model, time.monotonic() - t)
                except Exception as e:
                    log.warning("Local model %s warm-up failed: %s", model, str(e)[:120])

    async def _ask_local(self, model: str, messages: list[dict[str, Any]]) -> BrainReply:
        """Ollama's native /api/chat: 2-3x faster than its OpenAI-style API here (the long system
        prompt stays cached), and thinking can really be switched off."""
        url = self.cfg.local_llm_url.rstrip("/")
        if url.endswith("/v1"):
            url = url[:-3]
        body = {"model": model[len(LOCAL_PREFIX):], "messages": [_to_ollama(m) for m in messages],
                "tools": TOOLS, "stream": False, "think": False, "keep_alive": "60m",
                "options": {"temperature": 0.2, "num_predict": 512}}
        async with httpx.AsyncClient(timeout=120.0) as http:
            resp = await http.post(url + "/api/chat", json=body)
        resp.raise_for_status()
        msg = resp.json().get("message") or {}
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            arguments = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
            calls.append(ToolCall(id="local_" + uuid.uuid4().hex[:8], name=str(fn.get("name") or ""),
                                  arguments=arguments))
        content = str(msg.get("content") or "")
        assistant: dict[str, Any] = {"role": "assistant", "content": content}
        if calls:
            assistant["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in calls]
        if not calls and not content.strip():
            raise BrainError("empty answer")
        return BrainReply(assistant_message=assistant, tool_calls=calls, content=content)

    async def _ask_gemini(self, model: str, messages: list[dict[str, Any]]) -> BrainReply:
        """Fast Gemini REST call (supports both Vertex Express Mode AQ.* and AI Studio AIza* keys)."""
        key = self.cfg.gemini_api_key
        if not key:
            raise BrainError("GEMINI_API_KEY is missing.")
        model_id = model[len(GEMINI_PREFIX):]
        if key.startswith("AQ."):
            url = f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model_id}:generateContent"
        else:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"

        body = _to_gemini_payload(messages, model_id)
        http = self._get_gemini_http()
        resp = await http.post(url, params={"key": key}, json=body)
        if resp.status_code == 400 and "thinking" in resp.text.lower() and "thinkingConfig" in body.get("generationConfig", {}):
            body["generationConfig"].pop("thinkingConfig", None)
            resp = await http.post(url, params={"key": key}, json=body)
        if resp.status_code in (401, 403):
            self._cooldown[model] = time.monotonic() + 3600
            raise BrainError("Gemini API key is invalid or unauthorized.")
        if resp.status_code == 429:
            self._cooldown[model] = time.monotonic() + 8.0
            raise RuntimeError("Gemini rate limit (429)")
        if resp.status_code >= 400:
            raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:160]}")

        data = resp.json()
        candidates = data.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        calls: list[ToolCall] = []
        texts: list[str] = []
        for part in parts:
            if "functionCall" in part:
                fc = part["functionCall"]
                args = json.dumps(fc.get("args") or {}, ensure_ascii=False)
                calls.append(ToolCall(id="gem_" + uuid.uuid4().hex[:8], name=str(fc.get("name") or ""),
                                      arguments=args))
            elif "text" in part:
                texts.append(str(part["text"]))
        content = "".join(texts)
        assistant: dict[str, Any] = {"role": "assistant", "content": content}
        if calls:
            assistant["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in calls
            ]
        if not calls and not content.strip():
            raise RuntimeError("Gemini returned an empty response")
        return BrainReply(assistant_message=assistant, tool_calls=calls, content=content)


def _to_gemini_tool(tool: dict[str, Any]) -> dict[str, Any]:
    fn = tool.get("function") or {}
    decl: dict[str, Any] = {
        "name": fn.get("name"),
        "description": fn.get("description", ""),
    }
    params = fn.get("parameters") or {}
    if params.get("properties"):
        decl["parameters"] = params
    return decl


def _to_gemini_payload(messages: list[dict[str, Any]], model_id: str) -> dict[str, Any]:
    system_parts: list[dict[str, str]] = []
    contents: list[dict[str, Any]] = []
    id_to_name: dict[str, str] = {}

    def append_turn(role: str, parts: list[dict[str, Any]]) -> None:
        if not parts:
            return
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": parts})

    for m in messages:
        role = m.get("role")
        if role == "system":
            text = str(m.get("content") or "")
            if text:
                system_parts.append({"text": text})
        elif role == "user":
            append_turn("user", [{"text": str(m.get("content") or "")}])
        elif role == "assistant":
            parts: list[dict[str, Any]] = []
            text = str(m.get("content") or "")
            if text:
                parts.append({"text": text})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                tc_id = str(tc.get("id") or "")
                if tc_id and name:
                    id_to_name[tc_id] = name
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    args = {}
                parts.append({"functionCall": {"name": name, "args": args}})
            append_turn("model", parts)
        elif role == "tool":
            tc_id = str(m.get("tool_call_id") or "")
            fn_name = id_to_name.get(tc_id, "tool")
            append_turn("user", [{"functionResponse": {
                "name": fn_name,
                "response": {"result": str(m.get("content") or "")},
            }}])

    gen_cfg: dict[str, Any] = {"temperature": 0.2, "maxOutputTokens": 320}
    if "2.5" in model_id:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

    payload: dict[str, Any] = {
        "contents": contents,
        "tools": [{"functionDeclarations": [_to_gemini_tool(t) for t in TOOLS]}],
        "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
        "generationConfig": gen_cfg,
    }
    if system_parts:
        payload["systemInstruction"] = {"parts": system_parts}
    return payload


def _to_ollama(m: dict[str, Any]) -> dict[str, Any]:
    """OpenAI-style history message -> Ollama native (tool call arguments as objects)."""
    out: dict[str, Any] = {"role": m.get("role"), "content": m.get("content") or ""}
    if m.get("tool_calls"):
        calls = []
        for tc in m["tool_calls"]:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                args = {}
            calls.append({"function": {"name": fn.get("name"), "arguments": args}})
        out["tool_calls"] = calls
    return out


def _retry_after(e: openai.RateLimitError, default: float) -> float:
    try:
        value = e.response.headers.get("retry-after")
        if value:
            return min(max(float(value), 1.0), 60.0)
    except Exception:
        pass
    return default


def _salvage(err: dict[str, Any]) -> BrainReply | None:
    """gpt-oss sometimes writes a correct finish call but names the tool 'commentary' (its
    internal channel name), and Groq rejects it. If the arguments are a finish reply, use them."""
    raw = err.get("failed_generation")
    if not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("name") not in ("commentary", "final", "analysis", "json"):
        return None
    args = data.get("arguments")
    if not isinstance(args, dict) or not str(args.get("say") or "").strip():
        return None
    arguments = json.dumps({"success": bool(args.get("success", True)), "say": str(args["say"])},
                           ensure_ascii=False)
    call = ToolCall(id="salvaged_" + uuid.uuid4().hex[:8], name="finish", arguments=arguments)
    assistant = {"role": "assistant", "content": "", "tool_calls": [
        {"id": call.id, "type": "function", "function": {"name": "finish", "arguments": arguments}}]}
    return BrainReply(assistant_message=assistant, tool_calls=[call])


def parse_args(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}
