"""Server-side chat runs.

A run is one reply: the model -> tool -> model loop for a single chat, on its own thread.
Runs keep going when the window switches chats or closes, several chats can run at once,
and approvals wait here until the user answers in any open window.

Each chat has a Channel of numbered events. A window subscribes over Server-Sent Events,
gets a full "snapshot" first, then live events:
  snapshot  {chat, status, approval}       full state (also sent when a run starts)
  message   {index, message}               a message was added or replaced
  delta     {index, content, thinking}     streamed text appended to a message
  status    {status, model}                "running" | "waiting" | "idle"
  approval  {approval}                     a write/model change needs the user's answer
  approval_done {id}                       that question was answered or withdrawn
  context   {...}                          what the context budget did for this request
  usage     {session, today, context}      token counts after a model response
  untrusted {untrusted}                    the chat read web content (see capabilities.policy)
  balance_wait {balance, minimumUsd}       the reply paused because the Ollama balance is too low

Balance guard: before every model request a reply checks the Ollama balance (cached, shared).
At or below the minimum in Settings, a reply that has already worked makes one last request
without tools to summarize its progress ("wrap-up"), then pauses with status "paused". It
re-checks about once a minute (or at once on "Check now") and continues when the balance is
above the minimum again. If the balance can't be read, replies keep working.

Subtasks: a reply can start child chats (start_subtask). Each runs as its own Run; the
parent starts all subtasks requested in one step, then waits for them and returns each
child's final answer as that tool call's result. Stopping a parent stops its children.

Messages between a parent and its subtasks:
  message_parent (child)    a note to the parent, or a question (wait_for_reply) that pauses
                            the child until the parent answers
  message_subtask (parent)  an answer to a child's question, or a follow-up the child reads
                            before its next step; a finished child continues with it as a new reply
  wait_subtasks (parent)    wait for results and messages
A parent waiting for its subtasks stops waiting as soon as one asks a question, so the model can
answer it. A reply that ends while its subtasks are still running or unread gets a reminder
(at most SUBTASK_REMINDERS times); subtasks still running when it ends are stopped. Messages
from a subtask that read web content make the parent untrusted, and the other way round.
The engine is created by server.py with the server module as `srv`, which provides
storage, tools, approvals and the Ollama Cloud connection.

Stop: cancel() sets the run's Stop signal. Model requests, approvals, the balance pause, commands
and Git calls watch it and end at once. If the reply's thread still hasn't finished STOP_GRACE
seconds later (a step that can't be interrupted), the engine ends the reply anyway (abandon()):
the stuck step is marked as stopped, the chat is saved and free again, and anything that thread
does afterwards is ignored.
"""

import collections
import copy
import json
import re
import os
import secrets
import threading
import time
import urllib.error

import capabilities
import commands
import context_budget
import gittools
import projects
import undo
import worktrees
import skills
import web

ACTION_TITLES = {"create_folder": "Create a folder?", "copy_path": "Copy this item?", "move_path": "Move or rename this item?",
                 "delete_path": "Move this item to the trash?", "restore_path": "Restore this item from the trash?"}
MANUAL_WHY = "This chat is in Manual mode, so file operations ask first. Change the mode in Session settings."

PROCESS_FIRST_WAIT = 4.0      # start_process: seconds of early output returned (a crash on start shows at once)
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]", "::1")
UPDATE_PAUSE = "Paused to install an app update. It continues by itself after the restart."
RESUME_NOTE = ("[Open AY Desktop restarted to install an update (now version %s) while you were working on this. "
               "Continue where you left off; your last step may have been cut short, so check before repeating it.%s]")
MAX_TASKS = 20                # update_tasks: items in a chat's task list
FROM_CHAT = '[Message from the chat "%s" (id %s). You can answer with message_chat.]\n'
MAX_TOOL_CALLS_PER_STEP = 25  # more in one model response is a runaway loop (1.17 diagnostics: one step asked for 3,481)
STALE_READ_BATCH = 20_000     # superseded file reads are left out in batches of at least this many tokens (each batch
                              # changes an old message once, so Ollama's cache of the request start is rebuilt rarely)
MAX_STEER_CHARS = 100_000  # a message typed while a reply runs
MAX_STEPS = 100  # model requests per reply when the config has no maxSteps (Settings > Usage & limits; 0 = no limit)
APPROVAL_WAIT = 1800          # seconds an approval waits before it counts as denied
EVENT_BUFFER = 5000
MAX_IMAGES = 10
MAX_IMAGE_CHARS = 20_000_000  # base64 characters per image
MAX_SUBTASKS_PER_REPLY = 6
MAX_DOCUMENTS = 10
CHANGING_TOOLS = {"write_file", "edit_file", "create_folder", "copy_path", "move_path", "delete_path", "restore_path"}
SUBTASK_RESULT_CHARS = 20_000
READ_SUBTASK_MESSAGES = 20    # read_subtask: messages returned by default (at most READ_SUBTASK_MAX)
READ_SUBTASK_MAX = 60
READ_SUBTASK_CHARS = 24_000   # read_subtask: characters returned at most
MAX_SUBTASK_MESSAGE = 8_000   # characters in one message between a parent and a subtask
MAX_MESSAGES = 30             # messages one reply can send to its parent or subtasks
QUESTION_WAIT = 1800          # seconds a subtask waits for the parent's answer
WAIT_SUBTASKS = 600           # default and
MAX_WAIT_SUBTASKS = 1800      # longest wait_subtasks call, in seconds
SUBTASK_REMINDERS = 2         # times a reply is reminded of unread subtasks before it may end
HISTORY = 30                  # finished replies kept for the Activity view
BALANCE_RECHECK = 60          # seconds between balance checks while paused
STOP_GRACE = 3                # seconds after Stop before a reply that is still busy is ended anyway
RETRY_CODES = {408, 425, 429, 500, 502, 503, 504, 529}  # Ollama errors that usually pass: the step is tried again
RETRY_DELAYS = (3, 10, 30)    # seconds before each retry
# A model request that sends nothing for this long is treated as stalled and tried again. Ollama Cloud's first token
# came within 5.5 s for 99% of 5,255 requests and 51 s at most (a 1M-token uncached prompt); a stalled request used to
# wait for the 600-second network timeout (10 minutes lost in the 1.22 comparison test).
STALL_SECONDS = 120
MANUAL_KEEP_TOKENS = 4_000    # "Compact" keeps about this much of the most recent conversation word for word
IDLE_FORGET = 600             # seconds after a reply ends before the engine forgets it (and its live events)
SESSION_FIELDS = ("title", "folders", "capabilities", "skills", "projectId", "untrusted", "webUrls")  # changed by the user, not the reply
STUCK_STEP = "Stopped: this step didn't finish, so the reply was ended when you pressed Stop."
WRAP_UP_NOTE = ("The user's Ollama balance is nearly used up, so this work must pause now. Do not call any tools. "
                "Write a short summary: what you have done so far, what is left to do, and anything the user should know. "
                "The work will continue later from this point.")
SUMMARY_INSTRUCTIONS = (
    "You compress a conversation between a user and an AI assistant so the assistant can continue the work with only "
    "your summary instead of the older messages. Write concise Markdown bullet points under these headings: Goal, "
    "Facts the user gave (in the order they were given), Decisions, Work done (in order), Open items. Keep every detail "
    "the assistant may need later: the user's requests and preferences, names, numbers, dates, file paths, code "
    "identifiers, commands run and their results, errors, and anything promised or still to do. Quote short exact "
    "values instead of paraphrasing them, and keep the order in which things happened. Leave out small talk and text "
    "that carries no information. If a summary so far is given, merge it with the new part into one updated summary, "
    "keeping its order. Never invent anything. At most about 800 words.")
STEP_REPORT_NOTE = (
    "You have used the %d steps this reply may take, so you must stop now. Do not call any tools. Write a progress report "
    "for the main chat, which keeps the project's plan and progress files: what you finished (files changed, checks you ran "
    "and their results), what is not done yet, problems or decisions it should know about, and exactly what to do next. "
    "It may tell you to continue from here.")
FAIL_STREAK = 3   # tool calls failing in a row: a subtask stops and asks the main chat; a main chat is told to change course
FAIL_PAUSE = 6    # a main chat whose tool calls keep failing pauses for "Continue"
FAIL_ASKED = ("[Automatic message] Your last %d tool calls failed:\n%s\nYou are paused until the main chat checks this and "
              "tells you what to do next; its answer follows.")
FAIL_QUESTION = ("[Automatic: %d tool calls failed in a row, so this subtask stopped and waits for you.]\n%s\n\nFind out what "
                 "is wrong (read the files or run a check yourself if needed), then reply with message_subtask saying exactly "
                 "what it should do next.")
FAIL_NOTE = ("[Automatic message] Your last %d tool calls failed:\n%s\nDon't repeat the same call. Find out why (read the "
             "file, check the path or the arguments), then take a different approach, or explain the problem to the user.")
QUESTION_ANSWER_CHARS = 4000
PLAN_NOTE = (
    "Plan mode: the user wants a plan before anything changes. Investigate with the read-only tools you have, then "
    "reply with a clear, numbered step-by-step plan (files to change, commands to run, risks, and questions for the "
    "user). Do not make any changes. The user will review the plan and then ask you to carry it out.")


class _Done:
    alive = False
    question = None
    status = "idle"


_DONE = _Done()  # stands in for a subtask that has no running reply


class RunError(Exception):
    """A run could not start (bad input, or this chat is already running)."""


class Denied(Exception):
    pass


def now_ms():
    return int(time.time() * 1000)


class Channel:
    """Numbered events for one chat, with waiting subscribers."""

    def __init__(self):
        self.cond = threading.Condition()
        self.events = []
        self.seq = 0
        self.subscribers = 0       # open windows following this chat (see server._events)
        self.last = time.time()    # last event, for forgetting idle chats (Engine.prune)

    def publish(self, event):
        with self.cond:
            self.last = time.time()
            self.seq += 1
            self.events.append((self.seq, event))
            if len(self.events) > EVENT_BUFFER:
                del self.events[:len(self.events) - EVENT_BUFFER]
            self.cond.notify_all()
            return self.seq

    def since(self, after, timeout):
        """Events newer than `after`. `gap` is True when some were already dropped from the buffer."""
        with self.cond:
            if self.seq <= after:
                self.cond.wait(timeout)
            gap = bool(self.events) and self.events[0][0] > after + 1 and after < self.seq
            return [e for e in self.events if e[0] > after], gap


class Engine:
    restarting = False  # set by pause_for_restart: replies stop at their next safe point

    def __init__(self, srv):
        self.srv = srv
        self.lock = threading.Lock()
        self.runs = {}
        self.channels = {}
        self.history = collections.deque(maxlen=HISTORY)
        self.balance_event = threading.Event()

    def channel(self, chat_id):
        with self.lock:
            return self.channels.setdefault(chat_id, Channel())

    def active(self, chat_id):
        run = self.runs.get(chat_id)
        return run if run and run.alive else None

    def busy(self, chat_id):
        return self.active(chat_id) is not None

    def any_active(self):
        return any(r.alive for r in list(self.runs.values()))

    def statuses(self):
        """Every running reply's status: running, waiting (for you), paused (low balance) or wrapping (its last
        request before pausing)."""
        self.prune()
        return {cid: ("wrapping" if r.wrapping_up and r.status == "running" else r.status)
                for cid, r in list(self.runs.items()) if r.alive}

    def snapshot(self, chat_id):
        """(snapshot event, channel seq it is current as of)."""
        ch = self.channel(chat_id)
        run = self.active(chat_id)
        if run:
            with run.lock:
                return run.snapshot_event(), ch.seq
        with ch.cond:
            seq = ch.seq
        try:
            chat = self.srv.load_chat(chat_id)
        except (OSError, ValueError):
            return {"type": "gone"}, seq
        chat.pop("_path", None)
        return {"type": "snapshot", "chat": chat, "status": "idle", "approval": None}, seq

    def start(self, chat_id, options, parent=None):
        limit = int(self.srv.load_config().get("maxConcurrentRuns") or 4)
        with self.lock:
            if self.active(chat_id):
                raise RunError("A reply is already running in this session.")
            running = sum(1 for r in self.runs.values() if r.alive)
            if running >= limit:
                raise RunError("%d replies are already running, which is the limit. Wait for one to finish, or raise "
                               "\"Replies at the same time\" in Settings." % running)
            run = Run(self, chat_id, options, parent)  # validates input and saves the user's message
            self.runs[chat_id] = run
        run.thread.start()
        return run

    def steer(self, chat_id, text, images=None, documents=None):
        """A message the user sent while a reply runs in this chat (with any pictures and documents): the reply reads it
        before its next step. Returns True when queued, False when no reply takes it (none is running, or it's finishing)."""
        text = str(text or "").strip()
        message = user_message(text, images, documents)
        if len(text) > MAX_STEER_CHARS:
            raise RunError("A message sent during a reply can be at most %d characters." % MAX_STEER_CHARS)
        run = self.active(chat_id)
        if run is None:
            return False
        a = run.approval
        if a and a["kind"] == "question" and text and not images and not documents and run.decide(a["id"], True, text):
            return "answered"  # the reply was waiting for the answer to its question (ask_user)
        with run.lock:
            if run.inbox_closed:
                return False
            run.inbox.append({"user": text, "message": message})
        with run.news:  # wakes a reply that is waiting for its subtasks
            run.news.notify_all()
        run.publish({"type": "queued", "count": sum(1 for m in run.inbox if isinstance(m, dict))})
        return True

    def pause_for_restart(self, wait=60):
        """Before the app restarts for an update: every reply stops at its next safe point (between steps), within
        `wait` seconds; replies waiting for you, for the balance or for a parent's answer stop at once. Returns the main
        chats to continue after the restart, with the subtasks that were stopped under them."""
        self.restarting = True
        live = [r for r in list(self.runs.values()) if r.alive]
        for r in live:
            if r.approval or r.status in ("waiting", "paused") or r.question is not None:
                r.paused_for_update = True
                r.cancel()
        end = time.time() + wait
        for r in live:
            r.thread.join(max(0.0, end - time.time()))
        for r in live:
            if r.alive:
                r.paused_for_update = True
        self.stop_all(wait=5)
        out = []
        for r in live:
            if r.parent is None and r.paused_for_update:
                kids = [self.runs[c] for c in r.children if c in self.runs]
                out.append({"chatId": r.chat_id, "title": r.chat.get("title", ""), "plan": r.plan, "think": r.think,
                            "subtasks": [{"id": k.chat_id, "title": k.chat.get("title", "")} for k in kids if getattr(k, "paused_for_update", False)]})
        return out

    def running_count(self):
        return sum(1 for r in list(self.runs.values()) if r.alive)

    def prune(self):
        """Forget replies that ended a while ago, and the live events of chats no window follows, so memory
        doesn't grow with every chat opened since the app started. A finished subtask is kept while its parent runs."""
        now = time.time()
        with self.lock:
            for cid, r in list(self.runs.items()):
                if r.alive or not r.ended or now - r.ended < IDLE_FORGET or (r.parent is not None and r.parent.alive):
                    continue
                del self.runs[cid]
            for cid, ch in list(self.channels.items()):
                if cid not in self.runs and ch.subscribers <= 0 and now - ch.last > IDLE_FORGET:
                    del self.channels[cid]

    def stop_all(self, wait=5):
        """Stop every reply at once (quitting), then wait up to `wait` seconds in total for them to end."""
        stopping = [r for r in list(self.runs.values()) if r.alive]
        for r in stopping:
            r.cancel()
        end = time.time() + wait
        for r in stopping:
            r.thread.join(max(0, end - time.time()))
        for r in stopping:
            if r.thread.is_alive():
                r.abandon()
        return len(stopping)

    def balance_changed(self):
        """Wake paused replies so they re-check the balance now."""
        self.balance_event.set()
        self.balance_event = threading.Event()

    def finished(self, run):
        self.history.appendleft(run.summary())

    def activity(self):
        active = [r.summary() for r in list(self.runs.values()) if r.alive]
        return {"active": sorted(active, key=lambda a: a["started"]), "recent": list(self.history)}

    def stop(self, chat_id, wait=0):
        run = self.active(chat_id)
        if run:
            run.cancel()
            if wait:
                run.thread.join(wait)
            threading.Thread(target=self._end_if_stuck, args=(run,), daemon=True, name="stop-%s" % chat_id).start()
        return bool(run)

    def _end_if_stuck(self, run):
        run.thread.join(STOP_GRACE)
        if run.thread.is_alive():
            run.abandon()

    def decide(self, chat_id, approval_id, approve, answer=None):
        run = self.active(chat_id)
        return bool(run and run.decide(approval_id, approve, answer))


class Run:
    def __init__(self, engine, chat_id, options, parent=None):
        self.engine, self.srv, self.chat_id = engine, engine.srv, chat_id
        self.parent = parent
        self.children = []
        self.started = time.time()
        self.ended = None
        self.steps = 0
        self.tokens = 0
        self.outcome = None
        self.d = {"prompt": 0, "output": 0, "cached": 0, "toolCalls": 0, "retries": 0, "steered": 0}  # for diagnostics
        self.current_tool = None   # the tool being run, so an approval knows what it was for (diagnostics)
        self.pending_images = []   # (picture, caption): screenshots and connector images, added after this step's tool results
        self.first_token = None    # when this step's first text, thinking or tool call arrived
        self.pause = None          # {"balance", "minimumUsd"} while waiting for the balance
        self.wrapping_up = False
        self.wrap_note = WRAP_UP_NOTE  # what a wrap-up step is told (low balance, or a subtask's step limit)
        self.fail_streak = []      # the tool calls that failed in a row, most recent last (check_failures)
        self.stalled = False       # the last model response went silent for STALL_SECONDS
        self.context_text = None   # (instructions, working files) as the reply's first request sent them (build_request)
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.status = "running"
        self.alive = True
        self.finishing = False     # the reply is being ended (normally, or by abandon())
        self.detached = False      # ended by abandon(): this run's thread may still be stuck; ignore what it does
        self.news = threading.Condition()  # subtasks' messages and finishes wake this run when it waits for them
        self.updates = []          # messages from subtasks the model hasn't seen yet
        self.pending = {}          # subtask chat id -> title: subtasks whose final result the model hasn't seen
        self.inbox = []            # messages delivered before this run's next model step: text from the parent chat,
                                   # or {"user": text} the user sent while this reply was running (Engine.steer)
        self.inbox_closed = False  # this reply is ending: new messages from the parent start a new reply instead
        self.question = None       # this subtask's question while it waits for the parent's answer
        self.sent = 0              # messages this reply sent to its parent or subtasks
        self.reminders = 0
        self.paused_seen = set()   # subtasks whose low-balance pause the model has been told about
        self.approval = None
        self.response = None
        self.use_tools = True
        self.plan = bool(options.get("plan"))      # plan mode: read-only tools and a plan as the answer
        self.from_chat = isinstance(options.get("fromChat"), dict)  # started by another chat: can't start replies elsewhere
        self.paused_for_update = False  # stopped by Engine.pause_for_restart (continued after the restart)
        self.compact_only = bool(options.get("compact"))  # "Compact": summarize older messages now, no reply
        self.compaction_failed = False             # summarize at most once per failed attempt per reply
        self.run_id = secrets.token_hex(6)         # tags file versions this reply kept, for "Undo this reply"
        think = options.get("think")
        self.think = think if think in (True, False, "low", "medium", "high") else None
        self.chat = self._prepare(options)
        self.thread = threading.Thread(target=self._main, daemon=True, name="run-%s" % chat_id)

    # ------------------------------------------------------------ setup
    def _prepare(self, options):
        srv = self.srv
        with srv.chat_lock(self.chat_id):
            try:
                chat = srv.load_chat(self.chat_id)
            except FileNotFoundError:
                raise RunError("This chat doesn't exist any more.")
            chat.pop("_path", None)
            msgs = chat.setdefault("messages", [])
            if options.get("regenerate"):
                while msgs and msgs[-1].get("role") != "user":
                    msgs.pop()
                if not msgs:
                    raise RunError("There is nothing to regenerate.")
            elif options.get("compact"):
                if sum(1 for m in msgs if m.get("role") == "user" and not m.get("auto")) < 2:
                    raise RunError("There is nothing to compact yet: this chat has only one message from you.")
            else:
                at = options.get("truncateAt")
                if at is not None:  # edit and resend: drop that user message and everything after it
                    if not isinstance(at, int) or not 0 <= at < len(msgs) or msgs[at].get("role") != "user":
                        raise RunError("That message can't be edited.")
                    del msgs[at:]
                text = options.get("text") or ""
                message = user_message(text, options.get("images"), options.get("documents"))
                if options.get("plan"):
                    message["plan"] = True
                if options.get("fromParent"):  # a message from the parent chat continues a finished subtask
                    message["auto"] = message["fromParent"] = True
                if options.get("resumed"):  # continued by the app after it restarted for an update
                    message["auto"] = message["resumed"] = True
                sender = options.get("fromChat")
                if isinstance(sender, dict):  # another main chat's message started this reply (message_chat)
                    message.update(auto=True, fromChat={"id": str(sender.get("id", "")), "title": str(sender.get("title", ""))[:100]},
                                   content=FROM_CHAT % (sender.get("title", ""), sender.get("id", "")) + text)
                msgs.append(message)
            if not chat.get("model"):
                raise RunError("Pick a model for this chat first.")
            c = chat.get("compaction")  # a summary of messages that an edit or regenerate removed is stale
            if isinstance(c, dict) and (not isinstance(c.get("upTo"), int) or c["upTo"] >= len(msgs)):
                chat.pop("compaction", None)
            chat["updated"] = now_ms()
            srv.save_chat(self.chat_id, chat)
        return chat

    # ------------------------------------------------------------ events and state
    def public_approval(self):
        a = self.approval
        return {"id": a["id"], "kind": a["kind"], "data": a["data"]} if a else None

    def snapshot_event(self):
        chat = copy.deepcopy(self.chat)
        try:  # the name, folders and permissions the user changed while this reply runs live on disk
            disk = self.srv.load_chat(self.chat_id)
            for key in SESSION_FIELDS:
                if key in disk:
                    chat[key] = disk[key]
                else:
                    chat.pop(key, None)
        except (OSError, ValueError):
            pass
        return {"type": "snapshot", "chat": chat, "status": self.status, "approval": self.public_approval(),
                "pause": copy.deepcopy(self.pause), "started": int(self.started * 1000)}

    def refresh_session(self, disk):
        """The user renamed the chat or changed its settings while this reply runs: keep this copy current and
        tell open windows."""
        with self.lock:
            changed = {}
            for key in SESSION_FIELDS:
                if key in disk:
                    self.chat[key] = changed[key] = copy.deepcopy(disk[key])
                elif key in self.chat:
                    self.chat.pop(key, None)
                    changed[key] = None
            self.publish({"type": "session", "chat": changed})

    def publish(self, event):
        if not self.detached:
            self.engine.channel(self.chat_id).publish(event)

    def add(self, message):
        with self.lock:
            if self.detached:  # a stuck step returned after Stop ended the reply: keep it out of the chat
                return len(self.chat["messages"]) - 1
            self.chat["messages"].append(message)
            idx = len(self.chat["messages"]) - 1
            self.publish({"type": "message", "index": idx, "message": copy.deepcopy(message)})
            return idx

    def update(self, idx, **fields):
        """Set fields on a message; a value of None removes that field."""
        with self.lock:
            if self.detached:
                return
            m = self.chat["messages"][idx]
            for key, value in fields.items():
                if value is None:
                    m.pop(key, None)
                else:
                    m[key] = value
            self.publish({"type": "message", "index": idx, "message": copy.deepcopy(m)})

    def delta(self, idx, content, thinking):
        with self.lock:
            if self.detached:
                return
            m = self.chat["messages"][idx]
            m["content"] = (m.get("content") or "") + content
            m["thinking"] = (m.get("thinking") or "") + thinking
            self.publish({"type": "delta", "index": idx, "content": content, "thinking": thinking})

    def set_status(self, status):
        with self.lock:
            if self.detached:
                return
            self.status = status
            self.publish({"type": "status", "status": status, "model": self.chat.get("model"), "started": int(self.started * 1000)})

    def save(self):
        """Write messages, model and usage; folders/permissions/title keep what is on disk."""
        if not self.detached:
            self._write()

    def _write(self):
        srv = self.srv
        with self.lock:
            msgs = copy.deepcopy(self.chat["messages"])
            model, usage, context = self.chat.get("model"), copy.deepcopy(self.chat.get("usage")), copy.deepcopy(self.chat.get("context"))
            compaction = copy.deepcopy(self.chat.get("compaction"))
            tasks = copy.deepcopy(self.chat.get("tasks"))
        with srv.chat_lock(self.chat_id):
            try:
                disk = srv.load_chat(self.chat_id)
            except (OSError, ValueError):
                return  # deleted meanwhile
            disk["messages"], disk["model"], disk["updated"] = msgs, model, now_ms()
            if usage: disk["usage"] = usage
            if context: disk["context"] = context
            if compaction: disk["compaction"] = compaction
            else: disk.pop("compaction", None)
            if tasks: disk["tasks"] = tasks
            srv.save_chat(self.chat_id, disk)

    def summary(self):
        with self.lock:
            status = self.status if self.alive else (self.outcome or "done")
            if self.alive and status == "running":
                status = "wrapping" if self.wrapping_up else "asking" if self.question is not None else status
            return {"chatId": self.chat_id, "title": self.chat.get("title", ""), "parentId": self.chat.get("parentId"),
                    "model": self.chat.get("model", ""), "status": status,
                    "approval": self.approval["kind"] if self.approval else None, "started": int(self.started * 1000),
                    "pause": copy.deepcopy(self.pause),
                    "seconds": int((self.ended or time.time()) - self.started), "steps": self.steps, "tokens": self.tokens,
                    "children": list(self.children)}

    # ------------------------------------------------------------ control from other threads
    def cancel(self):
        self.cancelled.set()
        for child in list(self.children):  # stopping a reply stops its subtasks
            self.engine.stop(child)
        with self.lock:
            a, r = self.approval, self.response
        if a:
            a["event"].set()  # result stays False -> denied
        self.engine.balance_changed()  # a paused reply notices the stop at once (others just re-check once)
        if r is not None:
            try: r.close()  # unblocks the streaming read
            except Exception: pass  # noqa: BLE001

    def decide(self, approval_id, approve, answer=None):
        with self.lock:
            a = self.approval
            if not a or a["id"] != approval_id or a["event"].is_set():
                return False
            if a["kind"] == "question":  # ask_user: the answer's text, or False when the user skipped it
                text = str(answer or "").strip()[:QUESTION_ANSWER_CHARS]
                if approve and not text:
                    return False
                a["result"] = text if approve else False
                a["event"].set()
                return True
            a["result"] = bool(approve)
            a["event"].set()
            return True

    def wait_approval(self, kind, data):
        asked_at = time.time()
        a = {"id": secrets.token_hex(8), "kind": kind, "data": data, "event": threading.Event(), "result": False}
        with self.lock:
            self.approval = a
            self.publish({"type": "approval", "approval": self.public_approval()})
        self.set_status("waiting")
        a["event"].wait(APPROVAL_WAIT)
        with self.lock:
            self.approval = None
            self.publish({"type": "approval_done", "id": a["id"]})
        if not self.cancelled.is_set():
            self.set_status("running")
        self.srv.diag("approval", what=self.current_tool or kind, approval=kind, allowed=bool(a["result"]) and not self.cancelled.is_set(),
                      stopped=self.cancelled.is_set(), waitMs=int((time.time() - asked_at) * 1000))
        return False if self.cancelled.is_set() else a["result"]  # True/False, or a question's answer text

    # ------------------------------------------------------------ the loop
    def _main(self):
        srv = self.srv
        try:
            self.publish(self.snapshot_event())
            if not srv.api_key(srv.load_config()):
                self.add({"role": "assistant", "content": "", "model": self.chat.get("model", ""),
                          "error": "Add your Ollama API key in Settings to use Ollama Cloud."})
                return
            if self.compact_only:
                self.manual_compact()
                return
            for step in self.step_numbers(bool(self.chat.get("parentId"))):
                if self.engine.restarting:  # the app is restarting for an update: stop here, continue after it
                    self.paused_for_update = True
                    self.add({"role": "assistant", "content": "", "model": self.chat["model"], "error": UPDATE_PAUSE, "updatePause": True})
                    break
                if self.cancelled.is_set() or not self.balance_gate():
                    break
                self.read_inbox()
                idx = self.add({"role": "assistant", "content": "", "thinking": "", "model": self.chat["model"], "_live": True})
                self.stream_step(idx)
                reply = self.chat["messages"][idx]
                if self.cancelled.is_set() or reply.get("error"):
                    break
                if not reply.get("tool_calls"):
                    if self.remind_subtasks():
                        continue
                    with self.lock:  # a message from the parent that came in during this step gets one more step
                        if self.inbox:
                            continue
                        self.inbox_closed = True
                    break
                calls = reply["tool_calls"]
                if len(calls) > MAX_TOOL_CALLS_PER_STEP:  # a runaway response: run the first ones, tell the model
                    self.update(idx, tool_calls=calls[:MAX_TOOL_CALLS_PER_STEP])
                    srv.diag("tool_cap", model=self.chat["model"], requested=len(calls), ran=MAX_TOOL_CALLS_PER_STEP)
                    skipped = len(calls) - MAX_TOOL_CALLS_PER_STEP
                    calls = calls[:MAX_TOOL_CALLS_PER_STEP]
                else:
                    skipped = 0
                started = []  # subtasks requested in this step run at the same time
                for call in calls:
                    if self.cancelled.is_set():
                        break
                    name, args = parse_call(call)
                    if name == "start_subtask":
                        launched = self.start_subtask(args)
                        if launched:
                            started.append(launched)
                    else:
                        self.run_tool_call(call)
                if started:
                    self.finish_subtasks(started)
                if self.pending_images:  # the model sees them, and the chat shows them with their captions
                    shots, self.pending_images = self.pending_images, []
                    self.add({"role": "user", "auto": True, "shots": True, "content": "[%s]" % "; ".join(c for _, c in shots),
                              "images": [b for b, _ in shots], "captions": [c for _, c in shots]})
                if skipped:
                    self.add({"role": "user", "auto": True, "content": "[Only the first %d of the %d tool calls in your last step ran; %d were "
                              "skipped. Ask for the ones you still need in your next step, a few at a time.]"
                              % (MAX_TOOL_CALLS_PER_STEP, MAX_TOOL_CALLS_PER_STEP + skipped, skipped)})
                self.save()
                if not self.check_failures():
                    break
            else:
                parent = self.parent
                if parent is not None and parent.alive and not parent.finishing and not self.cancelled.is_set():
                    self.wrap_up(STEP_REPORT_NOTE % self.steps_taken, report=True)  # the main chat gets a progress report
                self.add({"role": "assistant", "content": "", "model": self.chat["model"],
                          "error": "Paused after %d steps, the limit for one reply (Settings > Usage & limits). "
                                   "Continue to carry on where it stopped." % self.steps_taken, "stepLimit": True})
        except Exception as e:  # noqa: BLE001 - never leave a run stuck in "running"
            srv.diag("error", where="reply", type=type(e).__name__)
            self.add({"role": "assistant", "content": "", "model": self.chat.get("model", ""), "error": "Unexpected error: %s" % e})
        finally:
            with self.lock:
                ending = not self.finishing  # False when Stop already ended this reply (abandon)
                self.finishing = True
                self.inbox_closed = True
            if ending:
                self.stop_own_subtasks()
                self._finish()

    def abandon(self):
        """End a stopped reply whose thread is stuck in a step that can't be interrupted. The step is marked as
        stopped and the chat is saved and freed; whatever the stuck thread does later is ignored."""
        with self.lock:
            if self.finishing or not self.alive:
                return False
            self.finishing = True
            for m in self.chat["messages"]:
                if m.get("_running"):
                    m.update(content=STUCK_STEP, isError=True)
        self._finish(detach=True)
        return True

    def _finish(self, detach=False):
        """Clear live flags, save, and mark the reply finished (status "idle")."""
        with self.lock:
            for m in self.chat["messages"]:
                for flag in ("_live", "_running", "_approval", "_modelApproval", "_actionApproval"):
                    m.pop(flag, None)
            last = self.chat["messages"][-1] if self.chat["messages"] else {}
            self.outcome = "stopped" if self.cancelled.is_set() else "error" if last.get("error") else "done"
            self.ended = time.time()
            self.approval = None
            if detach:
                self.detached = True  # from here on, the stuck thread's writes are ignored
        if not self.compact_only:
            self.diag_reply(last)
        channel = self.engine.channel(self.chat_id)
        if detach:
            with self.lock:
                channel.publish(self.snapshot_event())  # windows drop the stuck step's live state
        try:
            self._write()  # before the run counts as finished, so a new reply can't start from an older file
        finally:
            with self.lock:
                self.alive = False
                self.status = "idle"
            self.engine.finished(self)
            channel.publish({"type": "status", "status": "idle", "model": self.chat.get("model")})
            if self.parent is not None:  # a parent waiting for this subtask wakes up
                with self.parent.news:
                    self.parent.news.notify_all()

    def diag_reply(self, last):
        """Diagnostics: one line per finished reply (numbers and fixed names only; see diagnostics.py)."""
        err = str(last.get("error") or "")
        outcome = ("stepLimit" if last.get("stepLimit") else self.outcome if self.outcome != "error" else
                   "tokenLimit" if "token limit" in err else "noKey" if "API key" in err else
                   "unreachable" if "reach Ollama" in err else "broken" if "ended before" in err else
                   "unexpected" if err.startswith("Unexpected") else "modelError")
        try:
            mode = capabilities.policy(self.srv.saved_tool_config(self.chat_id))["mode"]
        except Exception:  # noqa: BLE001 - the chat may be gone
            mode = None
        self.srv.diag("reply", model=self.chat.get("model"), mode=mode, plan=self.plan, subtask=self.parent is not None,
                      steps=self.steps, ms=int((time.time() - self.started) * 1000), outcome=outcome,
                      promptTokens=self.d["prompt"], outputTokens=self.d["output"], cachedTokens=self.d["cached"],
                      toolCalls=self.d["toolCalls"], retries=self.d["retries"], subtasks=len(self.children),
                      steered=self.d["steered"], wrapUp=self.wrapping_up)

    def build_request(self, model):
        """The request for one model step. Its start (instructions, tools, summary, history) stays the same
        from step to step and turn to turn, so Ollama can bill it at the cached-input rate; anything that
        changes per request (the wrap-up note) goes at the end."""
        srv = self.srv
        fcfg = srv.saved_tool_config(self.chat_id)  # fresh from disk: permissions/skills may change mid-run
        specs, where = srv.tool_specs(fcfg, plan=self.plan) if self.use_tools else ([], "")
        if self.parent is None:  # message_parent only reaches a parent whose reply started this one
            specs = [x for x in specs if x["function"]["name"] != "message_parent"]
        names = {x["function"]["name"] for x in specs}
        # The project's instructions (AGENTS.md, instruction files, memory) and the plan and progress files are read once
        # per reply: when the model changes them mid-reply, the start of every later request would change and Ollama's
        # cache would be lost for the whole conversation (3 full re-reads in a 75-step test). The model knows what it
        # wrote; subtasks it starts and the next reply read the files as they are then.
        if self.context_text is None:
            self.context_text = (srv.instructions_prompt(fcfg), srv.working_files_prompt(fcfg, "write_file" in names and not self.plan))
        instructions, working = self.context_text
        system = [instructions, skills.prompt(srv.skills_root(), fcfg.get("skills") or [],
                                              "read_skill_file" in names, "run_command" in names)]
        system.append(working)
        if specs:
            system.append(srv.tool_system_note(fcfg, specs, where))
        elif fcfg.get("parentId"):  # no tools (a wrap-up, or a model without tools): it's still a helper
            system.append("You are a subtask helper: do the task you were given and finish with a complete, self-contained answer.")
        if self.plan:
            system.append(PLAN_NOTE)
        note = "\n\n".join(x for x in system if x)
        overhead = (len(note) + len(json.dumps(specs))) // context_budget.CHARS_PER_TOKEN if (note or specs) else 0
        context_tokens = srv.model_info(model).get("context_length")
        budget_name = srv.load_config().get("contextBudget")
        self.mark_stale_reads()
        for attempt in range(2):
            with self.lock:
                history = lighten([m for m in copy.deepcopy(self.chat["messages"]) if not m.get("_live")])
                compaction = copy.deepcopy(self.chat.get("compaction"))
            msgs, info = context_budget.build(history, context_tokens, budget_name, overhead, compaction)
            if not info["needsCompaction"] or attempt or self.compaction_failed:
                break
            self.compact(model, history, compaction, context_tokens, budget_name, overhead)
        body = {"model": model, "messages": msgs, "stream": True}
        if self.think is not None:
            body["think"] = self.think
        if specs:
            body["tools"] = specs
        if note:
            if msgs and msgs[0]["role"] == "system" and not msgs[0]["content"].startswith(context_budget.SUMMARY_PREFIX):
                msgs[0] = dict(msgs[0], content=note + "\n\n" + msgs[0]["content"])
            else:
                msgs.insert(0, {"role": "system", "content": note})
        if self.wrapping_up:
            msgs.append({"role": "system", "content": self.wrap_note})
        self.publish(dict(info, type="context"))
        return body, info

    def mark_stale_reads(self):
        """Mark file reads that a later read or change of the same file replaced, once enough have piled up
        (STALE_READ_BATCH): lighten() then sends a one-line note instead of their old content. The mark is saved, so
        the request stays the same from then on and Ollama's cache of it keeps working."""
        with self.lock:
            msgs = self.chat["messages"]
            later, stale = set(), []
            for m in reversed(msgs):
                if m.get("role") != "tool" or m.get("_running"):
                    continue
                name, path = m.get("tool_name"), _norm_path(m.get("target") or m.get("display"))
                if not path:
                    continue
                if name == "read_file":
                    if path in later and not m.get("stale") and not m.get("isError"):
                        stale.append(m)
                    later.add(path)
                elif name in FILE_CHANGES:
                    later.add(path)
            size = sum(len(str(m.get("content") or "")) for m in stale) // context_budget.CHARS_PER_TOKEN
            if size < STALE_READ_BATCH:
                return
            for m in stale:
                m["stale"] = True
        self.srv.diag("stale_reads", model=self.chat.get("model"), reads=len(stale), tokens=size)
        self.save()

    # ------------------------------------------------------------ compaction (see context_budget.py)
    def compact(self, model, history, compaction, context_tokens, budget_name, overhead, keep_budget=None):
        """Summarize older turns with the chat's model so the request fits the context budget.

        Big histories are folded chunk by chunk: each request gets the summary so far plus the next
        chunk. On any failure the request falls back to leaving out the oldest turns."""
        srv = self.srv
        plan = context_budget.plan_compaction(history, compaction, context_tokens, budget_name, overhead, keep_budget=keep_budget)
        if not plan:
            self.compaction_failed = True
            return
        start, split = plan
        summary = (compaction or {}).get("summary") if context_budget.valid_compaction(history, compaction) else ""
        text = context_budget.transcript(history[start:split])
        # One request when possible: the summarizer is limited by the model's window, not the user's budget.
        window = int(context_tokens or context_budget.DEFAULT_CONTEXT)
        chunk_chars = max(8_000, int(min(window, 200_000) * context_budget.CHARS_PER_TOKEN * 0.6))
        self.publish({"type": "compacting", "active": True})
        t0, ok = time.time(), False
        try:
            for at in range(0, max(1, len(text)), chunk_chars):
                if self.cancelled.is_set():
                    raise RunError("stopped")
                summary = self.summarize(model, summary, text[at:at + chunk_chars])
            record = {"upTo": split, "summary": summary, "at": now_ms(), "model": model, "messages": split}
            with self.lock:
                self.chat["compaction"] = record
                self.publish({"type": "compaction", "compaction": copy.deepcopy(record)})
            self.save()
            ok = True
        except Exception:  # noqa: BLE001 - the request still goes out, with the oldest turns left out
            self.compaction_failed = True
        finally:
            self.publish({"type": "compacting", "active": False})
            srv.diag("compaction", model=model, manual=keep_budget is not None, ok=ok, ms=int((time.time() - t0) * 1000),
                     messages=split - start, inTokens=len(text) // context_budget.CHARS_PER_TOKEN,
                     outTokens=len(summary or "") // context_budget.CHARS_PER_TOKEN if ok else 0)

    def manual_compact(self):
        """The user pressed Compact: summarize everything but the latest messages now, so later requests are smaller."""
        model = self.chat["model"]
        with self.lock:
            history = [m for m in copy.deepcopy(self.chat["messages"]) if not m.get("_live")]
            compaction = copy.deepcopy(self.chat.get("compaction"))
        before = (context_budget.valid_compaction(history, compaction) or {}).get("upTo", 0)
        context_tokens = self.srv.model_info(model).get("context_length")
        budget_name = self.srv.load_config().get("contextBudget")
        possible = context_budget.plan_compaction(history, compaction, context_tokens, budget_name, 0, keep_budget=MANUAL_KEEP_TOKENS)
        if not possible:
            self.publish({"type": "compact_done", "ok": False, "error": "Nothing older to summarize yet: only the latest messages are left."})
            return
        self.compaction_failed = False
        self.compact(model, history, compaction, context_tokens, budget_name, 0, keep_budget=MANUAL_KEEP_TOKENS)
        after = (self.chat.get("compaction") or {}).get("upTo", 0)
        if after > before and not self.compaction_failed:
            self.publish({"type": "compact_done", "ok": True, "messages": after})
        else:
            self.publish({"type": "compact_done", "ok": False, "error": "Couldn't summarize this chat just now. Try again in a moment."})

    def summarize(self, model, previous, chunk):
        srv = self.srv
        prompt = (("Summary so far:\n" + previous + "\n\n") if previous else "") + "Conversation to add to the summary:\n\n" + chunk
        body = {"model": model, "stream": False, "messages": [{"role": "system", "content": SUMMARY_INSTRUCTIONS},
                                                               {"role": "user", "content": prompt}]}
        caps = srv.model_info(model).get("capabilities") or []
        if "thinking" in caps:  # summarizing needs no long reasoning, and thinking tokens bill as output
            body["think"] = "low" if model.startswith("gpt-oss") else False
        with srv.upstream("/api/chat", body, timeout=300) as r:
            data = json.loads(r.read().decode("utf-8"))
        self.count_usage(int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0), int(data.get("prompt_eval_cached_count") or 0))
        out = ((data.get("message") or {}).get("content") or "").strip()
        if not out:
            raise RunError("empty summary")
        return out[:context_budget.SUMMARY_CHARS]

    def stream_step(self, idx):
        srv = self.srv
        model = self.chat["model"]
        with self.lock:
            reason = srv.limit_reached(self.chat)
        if reason:
            self.update(idx, error=reason, _live=None, thinking=None)
            return
        self.steps += 1
        attempt = 0
        while True:
            body, info = self.build_request(model)
            sent_at = time.time(); self.first_token = None
            try:
                r = srv.upstream("/api/chat", body, timeout=STALL_SECONDS)
            except urllib.error.HTTPError as e:
                msg = srv.http_error_text(e)
                if self.use_tools and "does not support tools" in msg.lower():
                    self.use_tools = False  # retry this step without any tools
                    self.update(idx, notice="This model doesn't support tools, so folder access is off for this reply.")
                    continue
                if e.code in RETRY_CODES and self.retry_wait(idx, attempt, "Ollama Cloud answered %d (%s)" % (e.code, msg[:120])):
                    attempt += 1; self.d["retries"] += 1
                    srv.diag("retry", model=model, code=e.code, attempt=attempt)
                    continue
                self.update(idx, error=msg, _live=None, thinking=None, notice=None)
                return
            except Exception as e:  # noqa: BLE001
                stalled = _timed_out(e)
                why = ("Ollama Cloud sent nothing for %d seconds" % STALL_SECONDS) if stalled else "Couldn't reach Ollama Cloud (%s)" % e
                if not self.cancelled.is_set() and self.retry_wait(idx, attempt, why):
                    attempt += 1; self.d["retries"] += 1
                    srv.diag("retry", model=model, code="stall" if stalled else "network", attempt=attempt)
                    continue
                self.update(idx, error="Could not reach Ollama Cloud: %s" % e, _live=None, thinking=None, notice=None)
                return
            self.stalled = False
            tool_calls, final, error, broken = self.read_stream(idx, r)
            if broken and not self.cancelled.is_set() and not tool_calls:
                # The connection ended (or went silent) before the reply finished: start this step again from the beginning.
                why = ("Ollama Cloud stopped sending for %d seconds" % STALL_SECONDS if self.stalled
                       else "The connection to Ollama ended before the reply finished")
                if self.retry_wait(idx, attempt, why, reset=True):
                    attempt += 1; self.d["retries"] += 1
                    srv.diag("retry", model=model, code="stall" if self.stalled else "broken", attempt=attempt)
                    continue
                error = "The connection to Ollama ended before the reply finished. Send a message to continue."
            break
        if attempt:
            self.update(idx, notice=None)
        fields = {"_live": None}
        stats = []
        if final:
            stats.append(self.record_usage(final, info))
            self.diag_step(model, body, info, final, sent_at, tool_calls, idx, attempt)
        if self.cancelled.is_set():
            stats.append("stopped")
        if error:
            fields["error"] = error
        if tool_calls and not self.cancelled.is_set():
            fields["tool_calls"] = tool_calls
        if stats and any(stats):
            fields["stats"] = " · ".join(s for s in stats if s)
        with self.lock:
            if not self.chat["messages"][idx].get("thinking"):
                fields["thinking"] = None
        self.update(idx, **fields)

    def diag_step(self, model, body, info, final, sent_at, tool_calls, idx, retries):
        """Diagnostics: one line per model request, with where its input tokens went (estimated from characters)."""
        parts = {"systemTokens": 0, "summaryTokens": 0, "userTokens": 0, "assistantTokens": 0, "toolResultTokens": 0}
        for m in body.get("messages") or []:
            role, text = m.get("role"), str(m.get("content") or "")
            size = len(text) + (len(json.dumps(m["tool_calls"])) if m.get("tool_calls") else 0)
            if role == "system":
                key = "summaryTokens" if text.startswith(context_budget.SUMMARY_PREFIX) else "systemTokens"
            else:
                key = {"user": "userTokens", "assistant": "assistantTokens", "tool": "toolResultTokens"}.get(role, "userTokens")
            parts[key] += size
        parts = {k: v // context_budget.CHARS_PER_TOKEN for k, v in parts.items()}
        parts["toolSpecTokens"] = len(json.dumps(body.get("tools") or [])) // context_budget.CHARS_PER_TOKEN if body.get("tools") else 0
        with self.lock:
            thinking = len(self.chat["messages"][idx].get("thinking") or "") if idx < len(self.chat["messages"]) else 0
        done = time.time()
        self.srv.diag("step", model=model, subtask=self.parent is not None, plan=self.plan, step=self.steps,
                      promptTokens=int(final.get("prompt_eval_count") or 0), outputTokens=int(final.get("eval_count") or 0),
                      cachedTokens=int(final.get("prompt_eval_cached_count") or 0), thinkingTokens=thinking // context_budget.CHARS_PER_TOKEN,
                      evalMs=int((final.get("eval_duration") or 0) / 1e6) or (  # Ollama Cloud sends no timings: estimate
                          int((done - self.first_token) * 1000) if self.first_token else 0),
                      loadMs=int((final.get("load_duration") or 0) / 1e6),
                      promptEvalMs=int((final.get("prompt_eval_duration") or 0) / 1e6), requestMs=int((done - sent_at) * 1000),
                      ttftMs=int((self.first_token - sent_at) * 1000) if self.first_token else 0, toolCalls=len(tool_calls or []),
                      contextWindow=int(info.get("contextTokens") or 0), budget=info.get("budget"), retries=retries,
                      omittedMessages=int(info.get("omittedMessages") or 0), summarizedMessages=int(info.get("summarizedMessages") or 0),
                      clippedToolResults=int(info.get("clippedToolResults") or 0), wrapUp=self.wrapping_up, **parts)

    def read_stream(self, idx, r):
        """Stream one model response into message idx. Returns (tool calls, final chunk, error, broken):
        broken means the connection ended without Ollama's final "done" chunk."""
        with self.lock:
            self.response = r
        tool_calls, final, error = [], None, None
        try:
            with r:
                while not self.cancelled.is_set():
                    line = r.readline()
                    if not line:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        j = json.loads(line)
                    except ValueError:
                        continue
                    if j.get("error"):
                        error = str(j["error"])
                        break
                    msg = j.get("message") or {}
                    content, thinking = msg.get("content") or "", msg.get("thinking") or ""
                    if (content or thinking or msg.get("tool_calls")) and self.first_token is None:
                        self.first_token = time.time()
                    if content or thinking:
                        self.delta(idx, content, thinking)
                    if msg.get("tool_calls"):
                        tool_calls.extend(msg["tool_calls"])
                    if j.get("done"):
                        final = j
                        break
        except Exception as e:  # noqa: BLE001 - includes the read failing after Stop closed it
            if not self.cancelled.is_set():
                self.stalled = _timed_out(e)  # nothing arrived for STALL_SECONDS
                return tool_calls, None, None, True
        finally:
            with self.lock:
                self.response = None
        return tool_calls, final, error, final is None and error is None and not self.cancelled.is_set()

    def retry_wait(self, idx, attempt, why, reset=False):
        """Wait before trying a model request again (temporary errors). False when out of retries or stopped."""
        if attempt >= len(RETRY_DELAYS) or self.cancelled.is_set():
            return False
        delay = RETRY_DELAYS[attempt]
        if reset:  # drop what the broken response streamed, so the retry starts clean
            with self.lock:
                if not self.detached:
                    self.chat["messages"][idx].update(content="", thinking="")
        self.update(idx, notice="%s. Trying again in %d s (attempt %d of %d)…" % (why, delay, attempt + 2, len(RETRY_DELAYS) + 1))
        self.cancelled.wait(delay)
        return not self.cancelled.is_set()

    def count_usage(self, prompt, output, cached=0):
        """Add tokens to this chat and today's totals. Returns (chat usage, today).
        cached: input tokens Ollama served from its cache (billed at the cheaper cached-input rate)."""
        with self.lock:
            u = self.chat.setdefault("usage", {"promptTokens": 0, "outputTokens": 0, "requests": 0})
            u["promptTokens"] += prompt
            u["outputTokens"] += output
            u["requests"] += 1
            if cached: u["cachedTokens"] = u.get("cachedTokens", 0) + cached
            self.tokens += prompt + output
            self.d["prompt"] += prompt; self.d["output"] += output; self.d["cached"] += cached
            session = dict(u)
        return session, self.srv.record_daily_usage(prompt, output, cached)

    def record_usage(self, final, info):
        prompt, output = int(final.get("prompt_eval_count") or 0), int(final.get("eval_count") or 0)
        session, today = self.count_usage(prompt, output, int(final.get("prompt_eval_cached_count") or 0))
        with self.lock:
            context = {"used": prompt + output, "limit": info["contextTokens"], "budget": info["budget"],
                       "omittedMessages": info["omittedMessages"], "clippedToolResults": info["clippedToolResults"],
                       "summarizedMessages": info.get("summarizedMessages", 0)}
            self.chat["context"] = context
        self.publish({"type": "usage", "session": session, "today": today, "context": context})
        speed = ""
        if output and final.get("eval_duration"):
            speed = " · %.1f tok/s" % (output / (final["eval_duration"] / 1e9))
        return "%d tokens%s" % (output, speed) if output else ""

    # ------------------------------------------------------------ balance guard
    def balance_gate(self):
        """Pause while the Ollama balance is at or below the minimum. False if the reply was stopped meanwhile."""
        srv = self.srv
        low, info, minimum = srv.balance_low()
        if not low:
            return True
        if self.steps:  # it has done some work: one last request, without tools, to summarize progress
            self.wrap_up()
            if self.cancelled.is_set():
                return False
        with self.lock:
            self.pause = {"balance": info, "minimumUsd": minimum}
            self.publish({"type": "balance_wait", "balance": info, "minimumUsd": minimum})
        self.save()
        self.set_status("paused")
        while not self.cancelled.is_set():
            self.engine.balance_event.wait(BALANCE_RECHECK)
            if self.cancelled.is_set():
                break
            low, info, minimum = srv.balance_low(max_age=BALANCE_RECHECK - 10)
            with self.lock:
                self.pause = {"balance": info, "minimumUsd": minimum}
                self.publish({"type": "balance_wait", "balance": info, "minimumUsd": minimum})
            if not low:
                break
        with self.lock:
            self.pause = None
            self.publish({"type": "balance_wait", "balance": None, "minimumUsd": minimum})
        if self.cancelled.is_set():
            return False
        if self.steps:  # tell the model why it's continuing after its summary
            self.add({"role": "user", "auto": True, "content": "[Automatic message] The Ollama balance is above $%.2f again. "
                      "Continue the work from where you stopped." % minimum})
        self.set_status("running")
        return True

    def step_numbers(self, child):
        """0, 1, 2, ... until the step limit. The limit is read before every step, so a change in Settings applies to
        replies already running (1.22.0 read it once, when the reply started)."""
        step = self.steps_taken = 0
        while True:
            limit = self.srv.step_limit(child)
            if limit and step >= limit:
                return
            yield step
            step = self.steps_taken = step + 1

    def wrap_up(self, note=None, report=False):
        """One last step without tools: a summary before a low-balance pause, or a subtask's progress report at its step limit."""
        message = {"role": "assistant", "content": "", "thinking": "", "model": self.chat["model"], "_live": True, "wrapUp": True}
        if report:
            message["stepReport"] = True
        idx = self.add(message)
        tools, self.use_tools, self.wrapping_up, self.wrap_note = self.use_tools, False, True, note or WRAP_UP_NOTE
        try:
            self.stream_step(idx)
        finally:
            self.use_tools, self.wrapping_up = tools, False
        self.save()

    def check_failures(self):
        """After a step. FAIL_STREAK tool calls failed in a row: a subtask stops and asks the main chat, which checks
        what's wrong and says what to do; a main chat is told to change course, and pauses (Continue) at FAIL_PAUSE.
        False ends the reply."""
        n = len(self.fail_streak)
        if n < FAIL_STREAK:
            return True
        recent = "\n".join("%d. %s" % (k + 1, f) for k, f in enumerate(self.fail_streak[-FAIL_STREAK:]))
        parent = self.parent
        if parent is not None and parent.alive and not parent.finishing:
            self.fail_streak = []
            self.add({"role": "user", "auto": True, "failures": True, "content": FAIL_ASKED % (FAIL_STREAK, recent)})
            self.srv.diag("fail_streak", model=self.chat.get("model"), subtask=True, calls=n)
            answer = self.ask_parent(FAIL_QUESTION % (FAIL_STREAK, recent))
            if answer is not None:
                self.add({"role": "user", "auto": True, "fromParent": True, "content": "[Message from the parent chat]\n" + answer})
                return True
            if not self.cancelled.is_set():
                self.add({"role": "assistant", "content": "", "model": self.chat["model"], "failLimit": True,
                          "error": "Stopped: %d tool calls failed in a row and the main chat didn't answer." % FAIL_STREAK})
            return False
        if n == FAIL_STREAK:
            self.add({"role": "user", "auto": True, "failures": True, "content": FAIL_NOTE % (FAIL_STREAK, recent)})
            self.srv.diag("fail_streak", model=self.chat.get("model"), subtask=False, calls=n)
            return True
        if n >= FAIL_PAUSE:
            self.fail_streak = []
            self.add({"role": "assistant", "content": "", "model": self.chat["model"], "failLimit": True,
                      "error": "Paused: %d tool calls failed in a row. Continue to carry on, or tell it what to change." % n})
            return False
        return True

    # ------------------------------------------------------------ subtasks
    def start_subtask(self, args):
        """Create and start a child chat. Returns (tool message index, child id), or None if it couldn't start."""
        srv = self.srv
        task = str(args.get("task") or "").strip()
        title = str(args.get("title") or task[:60] or "Subtask").strip()
        idx = self.add({"role": "tool", "tool_name": "start_subtask", "content": "", "display": title, "_running": True})
        try:
            chat = srv.saved_tool_config(self.chat_id)
            pol = capabilities.policy(chat)
            if not pol["subtasks"]:
                raise srv.ToolError("Subtasks are off for this session.")
            if not task or len(task) > 20_000:
                raise srv.ToolError("A task of 1-20,000 characters is required.")
            if len(self.children) >= MAX_SUBTASKS_PER_REPLY:
                raise srv.ToolError("This reply already started %d subtasks, the most allowed." % MAX_SUBTASKS_PER_REPLY)
            model = str(args.get("model") or "").strip() or None
            if model and model != chat.get("model"):
                if pol["modelControl"] == "fixed":
                    raise srv.ToolError("This session's model is fixed, so subtasks use %s." % chat.get("model"))
                if model not in [m["name"] for m in srv.get_models()[0]]:
                    raise srv.ToolError("Model is not currently available in Ollama Cloud: %s" % model)
                if pol["modelControl"] == "ask":
                    self.ask(idx, {"title": "Use a different model for this subtask?", "detail": "Subtask: %s\nModel: %s" % (title, model),
                                   "why": "This session asks you before changing models."}, "The user didn't allow the other model.")
            child_id = srv.create_subtask_chat(self.chat_id, title, model)
            if args.get("isolated"):  # its own Git worktree and branch (see worktrees.py)
                if gittools.level(pol) < 2:
                    srv.delete_chat(child_id)
                    raise srv.ToolError("Isolated subtasks need Git set to commit or more in Session settings.")
                try:
                    top, path, branch, base = worktrees.create(srv.data_root(), chat, child_id)
                except (worktrees.WorktreeError, gittools.GitError) as e:
                    srv.delete_chat(child_id)
                    raise srv.ToolError(str(e))
                with srv.chat_lock(child_id):
                    child = srv.load_chat(child_id)
                    child["folders"] = [f for f in child.get("folders") or []
                                        if os.path.normcase(os.path.realpath(f["path"])) != os.path.normcase(top)] + [{"path": path, "write": True}]
                    child["worktree"] = {"top": top, "path": path, "branch": branch, "base": base}
                    srv.save_chat(child_id, child)
                self.update(idx, display="%s (branch %s)" % (title, branch))
            self.update(idx, subtaskId=child_id)
            try:
                self.engine.start(child_id, {"text": task, "think": self.think}, parent=self)
            except RunError:
                srv.delete_chat(child_id)
                raise
            with self.lock:
                self.children.append(child_id)
            self.pending[child_id] = title
            return idx, child_id
        except Denied as e:
            self.update(idx, content=str(e), isError=True, _running=None)
        except (srv.ToolError, RunError, ValueError, OSError) as e:
            self.update(idx, content="Error: %s" % e, isError=True, _running=None)
        return None

    def finish_subtasks(self, started):
        """After a step that started subtasks: wait for them (or for a question from one), then give each
        start_subtask call its result."""
        ids = [cid for _, cid in started if cid in self.pending]
        reports, extra = self.collect(ids, None) if ids else ({}, "")
        for n, (idx, cid) in enumerate(started):
            text, failed = reports.get(cid, ("Started. Its result came back through wait_subtasks.", False))
            if extra and n == len(started) - 1:
                text += "\n\n" + extra
            self.update(idx, content=text, isError=True if failed else None, _running=None)

    def child_run(self, child_id):
        run = self.engine.runs.get(child_id)
        return run if run is not None and run.parent is self else None

    def collect(self, ids, timeout):
        """Wait until every subtask in ids has finished, one of this reply's subtasks asks a question, the
        timeout passes or Stop is pressed. Returns ({id: (text, failed)}, text of messages from other subtasks)."""
        end = None if timeout is None else time.time() + timeout
        with self.news:
            while not self.cancelled.is_set():
                running = [c for c in ids if (self.child_run(c) or _DONE).alive]
                asked = any(u["question"] for u in self.updates) or any((self.child_run(c) or _DONE).question for c in running)
                for c in running:
                    if (self.child_run(c) or _DONE).status != "paused":
                        self.paused_seen.discard(c)  # it continued: a later pause is news again
                paused = [c for c in running if (self.child_run(c) or _DONE).status == "paused" and c not in self.paused_seen]
                # every one still running is paused for the balance: waiting changes nothing, so this reply can pause too
                all_paused = running and all((self.child_run(c) or _DONE).status == "paused" for c in running)
                if not running or asked or paused or all_paused or self.user_waiting() or (end is not None and time.time() >= end):
                    break
                self.news.wait(0.5)
            news, self.updates = self.updates, []
        reports = {}
        for cid in ids:
            notes = [self.describe(u) for u in news if u["child"] == cid]
            run = self.child_run(cid)
            if run is not None and run.alive and not self.cancelled.is_set():
                title = self.pending.get(cid) or run.chat.get("title", "Subtask")
                text = 'Subtask "%s" (id %s) is still running.' % (title, cid)
                q = run.question
                if q is not None and not any(u is q for u in news):  # asked earlier and still unanswered
                    notes.append(self.describe(q))
                if run.status == "paused":
                    self.paused_seen.add(cid)
                    text = ('Subtask "%s" (id %s) is paused: the Ollama balance is at or below the minimum in Settings. It '
                            "continues by itself when the balance is topped up; call wait_subtasks then for its result." % (title, cid))
                    summary = next((m.get("content") for m in reversed(run.chat["messages"]) if m.get("wrapUp") and m.get("content")), "")
                    if summary:
                        text += " Its progress so far:\n\n" + summary[:SUBTASK_RESULT_CHARS]
                elif q is not None or any(u["question"] and u["child"] == cid for u in news):
                    text += (" It is waiting for your answer: reply with message_subtask (subtask \"%s\"), then call "
                             "wait_subtasks for its result." % cid)
                else:
                    text += " Call wait_subtasks again for its result."
                reports[cid] = ("\n\n".join(notes + [text]), False)
            else:
                text, failed = self.subtask_result(cid, run)
                self.pending.pop(cid, None)
                reports[cid] = ("\n\n".join(notes + [text]), failed)
        extra = "\n\n".join(self.describe(u) for u in news if u["child"] not in ids)
        for cid in {u["child"] for u in news}:
            self.absorb_untrusted(cid)
        return reports, extra

    def describe(self, u):
        if u["question"]:
            return 'Question from subtask "%s" (id %s), waiting for your answer:\n%s' % (u["title"], u["child"], u["text"])
        return 'Message from subtask "%s" (id %s):\n%s' % (u["title"], u["child"], u["text"])

    def absorb_untrusted(self, child_id):
        """What a subtask read on the web can reach this chat through its messages and results."""
        srv = self.srv
        try:
            chat = srv.load_chat(child_id)
        except (OSError, ValueError):
            return
        if chat.get("untrusted"):
            flag = srv.mark_untrusted(self.chat_id, "subtask: %s" % chat.get("title", "")[:120], chat.get("webUrls") or [])
            with self.lock:
                self.chat["untrusted"] = flag
                self.publish({"type": "untrusted", "untrusted": flag})

    def remind_subtasks(self):
        """The model ended its reply with subtasks still running or unread: remind it (a limited number of times)."""
        if not self.pending or self.reminders >= SUBTASK_REMINDERS or self.cancelled.is_set():
            return False
        self.reminders += 1
        names = ", ".join('"%s" (id %s)' % (t, c) for c, t in self.pending.items())
        self.add({"role": "user", "auto": True, "content": "[Automatic message] You haven't read the result of these subtasks yet: "
                  "%s. Call wait_subtasks to get them (answer any question with message_subtask first), then finish your "
                  "answer. Subtasks still running when your reply ends are stopped." % names})
        return True

    def stop_own_subtasks(self):
        for cid in list(self.children):
            run = self.child_run(cid)
            if run is not None and run.alive:
                self.engine.stop(cid)

    def read_inbox(self):
        """Messages sent while this reply was working, added before its next step: the user's own (as their
        messages), and the parent chat's (as automatic messages)."""
        with self.lock:
            msgs, self.inbox = self.inbox, []
        for item in msgs:
            if isinstance(item, dict) and "chat" in item:  # from another main chat (message_chat)
                sender = item["chat"]
                self.add({"role": "user", "auto": True, "fromChat": sender, "content": FROM_CHAT % (sender["title"], sender["id"]) + item["text"]})
            elif isinstance(item, dict):
                self.d["steered"] += 1
                self.add(dict(item.get("message") or {"role": "user", "content": item["user"]}, sentWhileRunning=True))
            else:
                self.add({"role": "user", "auto": True, "fromParent": True, "content": "[Message from the parent chat]\n" + item})

    def user_waiting(self):
        """The user sent a message this reply hasn't read yet."""
        with self.lock:
            return any(isinstance(m, dict) and "user" in m for m in self.inbox)

    def _message_text(self, args):
        text = str(args.get("message") or "").strip()
        if not text:
            raise self.srv.ToolError("The message is empty.")
        if len(text) > MAX_SUBTASK_MESSAGE:
            raise self.srv.ToolError("Messages can be at most %d characters." % MAX_SUBTASK_MESSAGE)
        if self.sent >= MAX_MESSAGES:
            raise self.srv.ToolError("This reply already sent %d messages, the most allowed." % MAX_MESSAGES)
        return text

    def ask_parent(self, text, idx=None):
        """Send the parent a question and wait for its answer (message_subtask). The answer, or None."""
        parent = self.parent
        u = {"child": self.chat_id, "title": self.chat.get("title", "Subtask"), "text": text, "question": True,
             "event": threading.Event(), "answer": None}
        self.question = u
        if idx is not None:
            self.update(idx, display="Asked: " + text[:160], _waitingParent=True)
        with parent.news:
            parent.updates.append(u)
            parent.news.notify_all()
        end = time.time() + QUESTION_WAIT
        try:
            while not u["event"].is_set() and not self.cancelled.is_set() and time.time() < end:
                if not parent.alive or parent.finishing:
                    break
                u["event"].wait(0.5)
        finally:
            self.question = None
            if idx is not None:
                self.update(idx, _waitingParent=None)
        return u["answer"]

    def message_parent(self, idx, args):
        """A subtask's note or question to the chat that started it."""
        parent = self.parent
        text = self._message_text(args)
        if parent is None or not parent.alive or parent.finishing:
            raise self.srv.ToolError("The chat that gave you this task isn't waiting for you any more. Put this in your final answer.")
        wait = args.get("wait_for_reply") in (True, "true", "True", 1)
        self.sent += 1
        if not wait:
            u = {"child": self.chat_id, "title": self.chat.get("title", "Subtask"), "text": text, "question": False,
                 "event": threading.Event(), "answer": None}
            with parent.news:
                parent.updates.append(u)
                parent.news.notify_all()
            return "Sent to the parent chat. It sees your message the next time it checks on you."
        answer = self.ask_parent(text, idx)
        if answer is not None:
            return "The parent chat answered:\n\n" + answer
        if self.cancelled.is_set():
            raise Denied("Stopped before the parent chat answered.")
        return ("The parent chat didn't answer (its reply ended or it waited too long). Continue with your best judgement "
                "and say in your final answer what you assumed.")

    def set_subtask_mode(self, idx, args):
        """The parent changes one of its subtasks' permission mode, never above its own (see capabilities.MODES)."""
        srv = self.srv
        pol = capabilities.policy(srv.saved_tool_config(self.chat_id))
        if not pol["subtasks"]:
            raise srv.ToolError("Subtasks are off for this session.")
        mode = str(args.get("mode") or "").strip().lower()
        if mode not in capabilities.MODES:
            raise srv.ToolError("mode must be manual, auto or bypass.")
        child_id, title = self.find_subtask(args.get("subtask"))
        self.update(idx, display="%s: %s" % (title, mode), subtaskId=child_id)
        if capabilities.MODES.index(mode) > capabilities.MODES.index(pol["mode"]):
            raise srv.ToolError("A subtask can't have more permissions than this chat (%s)." % pol["mode"])
        srv.update_permissions(child_id, {"capabilities": {"mode": mode}})
        srv.refresh_running(child_id)  # its next tool call follows the new mode
        return '"%s" is now in %s mode.' % (title, {"manual": "Manual approve", "auto": "Auto edits", "bypass": "Bypass permissions"}[mode])

    # ------------------------------------------------------------ background processes (dev servers, watchers)
    def start_process(self, idx, args):
        """Start a long-running command in the background, under run_command's rules and approvals."""
        srv = self.srv
        chat = srv.saved_tool_config(self.chat_id)
        plan = commands.prepare(chat, args, srv.load_config().get("allowedCommands") or [])
        self.update(idx, display=plan["line"])
        pol = capabilities.policy(chat)
        if pol["mode"] != "bypass" and (not plan["allowedBy"] or pol["askEveryCommand"]):
            self.ask(idx, {"title": "Start this background process?", "detail": "Folder: %s\nCommand: %s\nIt keeps running until it's stopped." % (plan["cwd"], plan["line"]),
                           "why": "It runs with your Windows account. Stop it from the Tasks panel or ask the model to stop it."},
                     "The user didn't allow starting this process.")
        name, job = srv.process_start(self.chat_id, plan, args.get("name"))
        end = time.time() + PROCESS_FIRST_WAIT
        while not job.done and time.time() < end and not self.cancelled.is_set():
            time.sleep(0.2)
        p = job.poll(0)
        state = ("It has already ended: %s" % (p["result"] or "")) if p["done"] else 'It is running in the background as "%s".' % name
        undo.record(srv.data_root(), "command", path=plan["line"])
        return "%s\nOutput so far:\n%s\n\nUse process_output to see more, and stop_process when it's no longer needed." % (state, p["output"][-3000:] or "(none yet)")

    def process_output(self, idx, args):
        job = self.srv.process_job(self.chat_id, args.get("name"))
        try:
            lines = max(1, min(int(args.get("lines") or 60), 400))
        except (TypeError, ValueError):
            lines = 60
        p = job.poll(0)
        self.update(idx, display="%s (%s)" % (job.name, "ended" if p["done"] else "running"))
        tail = "\n".join(p["output"].replace("\r\n", "\n").split("\n")[-lines:])
        state = ("ended: %s" % p["result"].splitlines()[-1] if p["result"] else "ended") if p["done"] else "running for %ds" % p["seconds"]
        return 'Process "%s" (%s), %s. Last %d lines:\n%s' % (job.name, p["line"], state, lines, tail or "(no output)")

    def stop_process(self, idx, args):
        job = self.srv.process_stop(self.chat_id, args.get("name"))
        self.update(idx, display=job.name)
        end = time.time() + 5
        while not job.done and time.time() < end:
            time.sleep(0.1)
        return 'Stopped "%s".' % job.name if job.done else 'Asked "%s" to stop; it is ending.' % job.name

    def read_terminal(self, idx, args):
        """The latest output of the user's terminal tabs in this chat (escape codes removed)."""
        import pty_win
        terms = pty_win.for_chat(self.chat_id)
        if not terms:
            raise self.srv.ToolError("This chat has no terminal open. The user opens one in the Terminal panel.")
        try:
            lines = max(1, min(int(args.get("lines") or 60), 400))
        except (TypeError, ValueError):
            lines = 60
        try:
            pick = terms[max(0, int(args.get("tab") or len(terms)) - 1)] if len(terms) > 1 else terms[0]
        except (TypeError, ValueError, IndexError):
            pick = terms[-1]
        self.update(idx, display="tab %d of %d" % (terms.index(pick) + 1, len(terms)))
        return "Terminal tab %d of %d (%s, in %s%s). Last %d lines:\n%s" % (
            terms.index(pick) + 1, len(terms), pick.title, pick.cwd, "" if pick.alive else ", ended", lines, pick.plain_tail(lines) or "(empty)")

    # ------------------------------------------------------------ the browser pane
    def browser_tool(self, idx, name, args):
        """Drive the browser pane (Electron, through the window). Your own app on this PC (localhost) is always
        allowed; other sites need web search, count as web content, and outside Bypass clicking or typing asks first."""
        srv = self.srv
        from urllib.parse import urlsplit
        chat = srv.saved_tool_config(self.chat_id)
        pol = capabilities.policy(chat)
        op = name[len("browser_"):]

        def local(url):
            host = (urlsplit(url).hostname or "").lower()
            return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")
        if op == "open":
            url = str(args.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                url = "http://" + url if url.startswith(("localhost", "127.0.0.1")) else url
            if not url.startswith(("http://", "https://")):
                raise srv.ToolError("Open an http:// or https:// address.")
            self.update(idx, display=url)
            if not local(url) and not pol["webSearch"]:
                raise srv.ToolError("Only pages on this PC (localhost) can be opened while web search is off for this chat.")
        current = url if op == "open" else srv.BROWSER.url
        external = bool(current) and not local(current)
        if op == "eval":
            script = str(args.get("script") or "")
            if not script.strip() or len(script) > 20_000:
                raise srv.ToolError("Send a script of 1-20,000 characters.")
            self.update(idx, display=" ".join(script.split())[:160])
        if op in ("click", "type", "eval") and external and pol["mode"] != "bypass":
            self.ask(idx, {"title": "Let the model act on this web page?", "detail": "Page: %s\nAction: %s %s" % (current, op, json.dumps(args)[:300]),
                           "why": "It's a site on the internet. Clicking or typing there can submit forms or change things in your accounts."},
                     "The user didn't allow acting on this page.")
        if op == "screenshot" and "vision" not in (srv.model_info(self.chat["model"]).get("capabilities") or []):
            raise srv.ToolError("This model can't see images. Use browser_read for the page's text and controls.")
        sent = {k: v for k, v in args.items() if k in ("ref", "text", "submit", "key", "new_tab", "full_page", "action", "tab", "size", "script")}
        if op == "open":
            sent["url"] = url  # the checked, complete address
        result = srv.BROWSER.call(op, sent, cancelled=self.cancelled)
        if external:
            flag = srv.mark_untrusted(self.chat_id, "page: %s" % str(result.get("url") or current)[:200], [])
            with self.lock:
                self.chat["untrusted"] = flag
                self.publish({"type": "untrusted", "untrusted": flag})
        self.update(idx, display=str(result.get("url") or current or op)[:200])
        if op == "screenshot":
            vp = result.get("viewport") or {}
            self.pending_images.append((result.get("image", ""), "Screenshot of %s, %sx%s (%s)" % (
                result.get("url") or "the page", result.get("width", "?"), result.get("height", "?"), vp.get("name", "browser"))))
            return "Took a %sx%s screenshot of %s (%s view); it follows as an image." % (
                result.get("width", "?"), result.get("height", "?"), result.get("url") or "the page", vp.get("name", "browser"))
        if op == "tabs":
            return "Browser tabs (* is the current one):\n" + ("\n".join(result.get("tabs") or []) or "(none open)")
        if op == "viewport":
            vp = result.get("viewport") or {}
            return "The page is now %sx%s (%s%s)." % (vp.get("width"), vp.get("height"), vp.get("name"), ", mobile" if vp.get("mobile") else "")
        if op == "console":
            return "Console messages (newest last):\n" + ("\n".join(result.get("messages") or []) or "(none)")
        if op == "eval":
            if result.get("reloaded"):
                return ("The page reloaded or moved to another address while the script ran (it is now %s), so the script's "
                        "return value was lost. Run a new browser_eval to check the page as it is now." % (result.get("url") or "unknown"))
            if result.get("error"):
                raise srv.ToolError("The script failed on %s: %s" % (result.get("url") or "the page", result["error"]))
            return "Result on %s:\n%s" % (result.get("url") or "the page", result.get("value", "null"))
        vp = result.get("viewport") or {}
        text = "Page: %s\nTitle: %s\nTab %s of %s, %sx%s (%s)\n" % (result.get("url", ""), result.get("title", ""), result.get("tab", 1), result.get("tabs", 1),
                                                                 vp.get("width", "?"), vp.get("height", "?"), vp.get("name", "laptop"))
        if result.get("note"):
            text += result["note"] + "\n"
        els = result.get("elements") or []
        text += "\nControls (use ref with browser_click / browser_type):\n" + ("\n".join(els) or "(none)")
        text += "\n\nText:\n" + (result.get("text") or "(empty)")
        return text[:24_000]

    # ------------------------------------------------------------ MCP connectors (mcp.py)
    def mcp_tool(self, idx, name, args):
        """Call a connector's tool. Outside Bypass, tools the server doesn't mark read-only ask first (unless the connector
        is set to never ask); results count as web content unless the connector is marked trusted."""
        srv = self.srv
        import mcp
        c, tool, ro = srv.mcp_tool(name)
        self.update(idx, display="%s · %s" % (c["name"], tool))
        pol = capabilities.policy(srv.saved_tool_config(self.chat_id))
        if pol["mode"] != "bypass" and not ro and c.get("trust") != "allow":
            self.ask(idx, {"title": "Let %s do this?" % c["name"], "detail": "Tool: %s\nArguments: %s" % (tool, json.dumps(args, ensure_ascii=False)[:1500]),
                           "why": "A connector tool can change things in the service or on this PC. Set the connector to never ask in Settings > Connectors."},
                     "The user didn't allow this connector call.")
        try:
            result = mcp.server_for(c, srv.APP_VERSION).call(tool, args)
        except mcp.MCPError as e:
            raise srv.ToolError(str(e))
        text, images, failed = mcp.result_parts(result)
        if not c.get("trusted"):
            flag = srv.mark_untrusted(self.chat_id, "connector: %s" % c["name"][:100], [])
            with self.lock:
                self.chat["untrusted"] = flag
                self.publish({"type": "untrusted", "untrusted": flag})
        if images and "vision" in (srv.model_info(self.chat["model"]).get("capabilities") or []):
            self.pending_images.extend((img, "Picture from %s (%s)" % (c["name"], tool)) for img in images[:4])
            text += "\n[%d image(s) follow]" % min(len(images), 4)
        if failed:
            raise srv.ToolError(text or "The connector reported an error.")
        return text or "(no output)"

    def update_tasks(self, idx, args):
        """The model's task list for this work, shown in the window's Tasks pane (the whole list each time)."""
        items = args.get("tasks")
        if isinstance(items, str):
            try:
                items = json.loads(items)
            except ValueError:
                items = None
        if not isinstance(items, list) or len(items) > MAX_TASKS:
            raise self.srv.ToolError("tasks must be a list of at most %d items." % MAX_TASKS)
        tasks = []
        for t in items:
            t = {"title": t} if isinstance(t, str) else t if isinstance(t, dict) else {}
            title = " ".join(str(t.get("title") or "").split())[:120]
            status = t.get("status") if t.get("status") in ("pending", "in_progress", "done") else "pending"
            if title:
                tasks.append({"title": title, "status": status})
        record = {"items": tasks, "updated": now_ms()}
        with self.lock:
            self.chat["tasks"] = record
            self.publish({"type": "tasks", "tasks": copy.deepcopy(record)})
        done = sum(1 for t in tasks if t["status"] == "done")
        self.update(idx, display="%d of %d done" % (done, len(tasks)))
        return "Task list updated: %d of %d done." % (done, len(tasks))

    def _other_chats(self):
        return [c for c in self.srv.list_chats() if not c.get("parentId") and c["id"] != self.chat_id]

    def _check_chat_messages(self):
        srv = self.srv
        if not srv.chat_messages_on():
            raise srv.ToolError("Messages between chats are off (Settings > Session defaults).")
        if self.chat.get("parentId"):
            raise srv.ToolError("Subtasks can only message the chat that started them.")

    def list_other_chats(self, idx):
        """The other main chats this chat can message (their titles and ids only)."""
        self._check_chat_messages()
        chats = self._other_chats()[:30]
        self.update(idx, display="%d chats" % len(chats))
        if not chats:
            return "There are no other chats."
        running = self.engine.statuses()
        return "Other chats (newest first):\n" + "\n".join(
            '- "%s" (id %s)%s' % (c.get("title", ""), c["id"], " · replying now" if c["id"] in running else "") for c in chats)

    def message_chat(self, idx, args):
        """Send a message to another main chat. A replying chat reads it before its next step; an idle one at its
        next reply, or now with start_reply (not from a reply that a message started, so chats can't ping-pong)."""
        srv = self.srv
        self._check_chat_messages()
        ref = str(args.get("chat") or "").strip()
        others = self._other_chats()
        match = [c for c in others if c["id"] == ref] or [c for c in others if c.get("title", "").strip().lower() == ref.lower()]
        if not ref or not match:
            raise srv.ToolError("No other chat is called %s. Use list_chats to see them." % (ref or "that"))
        if len(match) > 1:
            raise srv.ToolError('Several chats are called "%s"; use its id: %s.' % (ref, ", ".join(c["id"] for c in match)))
        target, title = match[0]["id"], match[0].get("title", "")
        text = self._message_text(args)
        self.update(idx, display="%s: %s" % (title, text[:160]))
        me = {"id": self.chat_id, "title": self.chat.get("title", "")}
        if self.chat.get("untrusted"):  # what this chat read can travel with its message
            srv.mark_untrusted(target, "chat: %s" % me["title"][:120], list(self.chat.get("webUrls") or []))
        self.sent += 1
        run = self.engine.active(target)
        if run is not None:
            with run.lock:
                queued = not run.inbox_closed
                if queued:
                    run.inbox.append({"chat": me, "text": text})
            if queued:
                with run.news:
                    run.news.notify_all()
                return 'Sent to "%s". It is replying now and reads your message before its next step.' % title
            end = time.time() + 10  # it is just finishing: wait, then deliver as below
            while run.alive and time.time() < end:
                run.thread.join(0.2)
        start = args.get("start_reply") in (True, "true", "True", 1)
        if start and not self.from_chat:
            try:
                self.engine.start(target, {"text": text, "fromChat": me, "think": self.think})
            except RunError as e:
                raise srv.ToolError(str(e))
            return 'Sent to "%s", which starts a reply to it now. Its answer stays in that chat; it can message you back.' % title
        with srv.chat_lock(target):
            if self.engine.active(target) is not None:
                raise srv.ToolError('"%s" just started a reply. Send the message again.' % title)
            chat = srv.load_chat(target)
            chat.setdefault("messages", []).append({"role": "user", "auto": True, "fromChat": me, "content": FROM_CHAT % (me["title"], me["id"]) + text})
            chat["updated"] = now_ms()
            srv.save_chat(target, chat)
        why = " (a reply that a message started can't start another)" if start else ""
        return 'Delivered to "%s"; it reads it at its next reply%s.' % (title, why)

    def list_subtasks(self, idx):
        """Every subtask of this chat (from this reply or earlier ones): status, model, size and its latest message."""
        srv = self.srv
        kids = [c for c in srv.list_chats() if c.get("parentId") == self.chat_id]
        self.update(idx, display="%d subtask%s" % (len(kids), "" if len(kids) == 1 else "s"))
        if not kids:
            return "This chat has no subtasks."
        live = self.engine.statuses()
        words = {"running": "running", "waiting": "waiting for the user's approval", "paused": "paused (low balance)", "wrapping": "wrapping up"}
        lines = []
        for c in kids:
            cid, run = c["id"], self.engine.runs.get(c["id"])
            if cid in live:
                state = "asking you a question (answer with message_subtask)" if run is not None and run.question is not None else words.get(live[cid], live[cid])
                state += ", %d steps so far" % run.steps if run is not None else ""
            else:
                state = {"stopped": "stopped", "error": "ended with an error"}.get(getattr(run, "outcome", None), "finished")
            try:
                chat = srv.load_chat(cid)
            except (OSError, ValueError):
                continue
            msgs = chat.get("messages") or []
            last = next((m for m in reversed(msgs) if m.get("role") == "assistant" and (m.get("content") or m.get("error"))), {})
            said = " ".join(str(last.get("content") or last.get("error") or "").split())[:240]
            unread = " Its result is unread (wait_subtasks)." if cid in self.pending else ""
            lines.append('- "%s" (id %s): %s · %s · %d messages.%s%s' % (c.get("title", ""), cid, state, chat.get("model", ""), len(msgs), unread,
                                                                         (" Latest: " + said) if said else ""))
        return "This chat's subtasks (%d):\n%s" % (len(kids), "\n".join(lines))

    def read_subtask(self, idx, args):
        """The parent reads the latest part of one of its subtasks' chats (its live copy while it runs)."""
        srv = self.srv
        if not capabilities.policy(srv.saved_tool_config(self.chat_id))["subtasks"]:
            raise srv.ToolError("Subtasks are off for this session.")
        child_id, title = self.find_subtask(args.get("subtask"))
        try:
            last = max(1, min(READ_SUBTASK_MAX, int(args.get("last") or READ_SUBTASK_MESSAGES)))
        except (TypeError, ValueError):
            last = READ_SUBTASK_MESSAGES
        run = self.engine.active(child_id)
        if run is not None:
            with run.lock:
                msgs = [m for m in copy.deepcopy(run.chat["messages"]) if not m.get("_live")]
                untrusted = bool(run.chat.get("untrusted"))
        else:
            chat = srv.load_chat(child_id)
            msgs, untrusted = chat.get("messages") or [], bool(chat.get("untrusted"))
        shown = [m for m in msgs if m.get("role") != "system"]
        part = shown[-last:]
        text = context_budget.transcript(part, tool_chars=800, message_chars=3_000)
        if len(text) > READ_SUBTASK_CHARS:
            text = "[... earlier part cut]\n" + text[-READ_SUBTASK_CHARS:]
        self.update(idx, display="%s (last %d)" % (title, len(part)), subtaskId=child_id)
        if untrusted:  # what it read can carry untrusted content into this chat
            self.absorb_untrusted(child_id)
        state = "still running" if run is not None else "finished"
        return 'Subtask "%s" (id %s, %s): the last %d of its %d messages.\n\n%s' % (title, child_id, state, len(part), len(shown), text or "(no messages yet)")

    def rename_subtask(self, idx, args):
        """The parent renames one of its subtasks (no approval: it changes only the chat's name)."""
        srv = self.srv
        if not capabilities.policy(srv.saved_tool_config(self.chat_id))["subtasks"]:
            raise srv.ToolError("Subtasks are off for this session.")
        child_id, title = self.find_subtask(args.get("subtask"))
        try:
            new = srv.session_actions.clean_title(args.get("title"))
        except ValueError as e:
            raise srv.ToolError(str(e))
        self.update(idx, display="%s → %s" % (title, new), subtaskId=child_id)
        with srv.chat_lock(child_id):
            chat = srv.load_chat(child_id)
            srv.session_actions.rename(chat, new)
            srv.save_chat(child_id, chat)
        srv.refresh_running(child_id)
        if child_id in self.pending:
            self.pending[child_id] = new
        return 'Renamed "%s" to "%s".' % (title, new)

    def delete_subtask(self, idx, args):
        """The parent deletes one of its subtasks, stopping it first if it runs. Outside Bypass the user approves it."""
        srv = self.srv
        pol = capabilities.policy(srv.saved_tool_config(self.chat_id))
        if not pol["subtasks"]:
            raise srv.ToolError("Subtasks are off for this session.")
        child_id, title = self.find_subtask(args.get("subtask"))
        running = self.engine.active(child_id) is not None
        self.update(idx, display=title, subtaskId=child_id)
        if pol["mode"] != "bypass":
            self.ask(idx, {"title": "Delete this subtask?",
                           "detail": "Subtask: %s%s" % (title, "\nIt is still running and will be stopped." if running else ""),
                           "why": "The subtask chat and its messages are deleted, which can't be undone. Files it changed stay as they are."},
                     "The user didn't allow deleting this subtask.")
        srv.delete_chat(child_id)
        self.pending.pop(child_id, None)
        return 'Deleted the subtask "%s"%s.' % (title, " (it was stopped first)" if running else "")

    def find_subtask(self, ref):
        """A subtask chat of this chat, by id or title (this reply's subtasks first)."""
        ref = str(ref or "").strip()
        if not ref:
            raise self.srv.ToolError("Name the subtask by its id or title.")
        kids = {c["id"]: c.get("title", "") for c in self.srv.list_chats() if c.get("parentId") == self.chat_id}
        if ref in kids:
            return ref, kids[ref]
        matches = [cid for cid, t in kids.items() if t.strip().lower() == ref.lower()]
        mine = [cid for cid in matches if cid in self.children]
        if len(mine) == 1 or len(matches) == 1:
            cid = (mine or matches)[0]
            return cid, kids[cid]
        if matches:
            raise self.srv.ToolError('Several subtasks are called "%s"; use its id: %s.' % (ref, ", ".join(matches)))
        raise self.srv.ToolError("No subtask of this chat is called %s." % ref)

    def message_subtask(self, idx, args):
        """The parent's answer or follow-up to one of its subtasks."""
        srv = self.srv
        if not capabilities.policy(srv.saved_tool_config(self.chat_id))["subtasks"]:
            raise srv.ToolError("Subtasks are off for this session.")
        child_id, title = self.find_subtask(args.get("subtask"))
        text = self._message_text(args)
        self.update(idx, display='%s: %s' % (title, text[:160]), subtaskId=child_id)
        if self.chat.get("untrusted") or capabilities.policy(srv.saved_tool_config(self.chat_id))["untrusted"]:
            srv.mark_untrusted(child_id, "parent chat", list(self.chat.get("webUrls") or []))
        run = self.child_run(child_id) or self.engine.active(child_id)
        self.sent += 1
        if run is not None and run.alive:
            if run.parent is not self:
                raise srv.ToolError("That subtask is busy with another reply. Try again when it has finished.")
            self.pending[child_id] = title
            q = run.question
            if q is not None and not q["event"].is_set():
                q["answer"] = text
                q["event"].set()
                return 'Answered the question from "%s". It continues now; call wait_subtasks for its result.' % title
            with run.lock:
                if not run.inbox_closed:
                    run.inbox.append(text)
                    return 'Sent to "%s". It reads your message before its next step; call wait_subtasks for its result.' % title
            end = time.time() + 10  # it is just finishing its answer: continue it with a new reply
            while run.alive and time.time() < end:
                run.thread.join(0.2)
            if run.alive:
                raise srv.ToolError('"%s" is finishing its answer. Call wait_subtasks, then send this again.' % title)
        if len(self.children) >= MAX_SUBTASKS_PER_REPLY:
            raise srv.ToolError("This reply already used %d subtasks, the most allowed." % MAX_SUBTASKS_PER_REPLY)
        try:
            self.engine.start(child_id, {"text": "[Message from the parent chat]\n" + text, "think": self.think, "fromParent": True},
                              parent=self)
        except RunError as e:
            raise srv.ToolError(str(e))
        with self.lock:
            self.children.append(child_id)
        self.pending[child_id] = title
        return ('"%s" had finished, so it continues with your message as a new reply. Call wait_subtasks for its answer.' % title)

    def wait_subtasks(self, args):
        refs = args.get("subtasks")
        if isinstance(refs, str):
            refs = [refs] if refs.strip() else []
        ids = [self.find_subtask(r)[0] for r in refs or []] or list(self.pending)
        try:
            timeout = max(5, min(int(args.get("timeout_seconds") or WAIT_SUBTASKS), MAX_WAIT_SUBTASKS))
        except (TypeError, ValueError):
            timeout = WAIT_SUBTASKS
        if not ids and not self.updates:
            return "None of your subtasks is running or unread."
        reports, extra = self.collect(ids, timeout)
        parts = [reports[c][0] for c in ids] + ([extra] if extra else [])
        if self.user_waiting():
            parts.append("The user sent you a message (next). Read it before waiting again.")
        if self.cancelled.is_set():
            raise Denied("Stopped.")
        return "\n\n---\n\n".join(p for p in parts if p)

    def subtask_result(self, child_id, child):
        """The final answer of a finished subtask, as text for the parent (and whether it failed)."""
        srv = self.srv
        try:
            chat = srv.load_chat(child_id)
        except (OSError, ValueError):
            return "The subtask chat was deleted.", True
        answer = next((m for m in reversed(chat.get("messages") or [])
                       if m.get("role") == "assistant" and (m.get("content") or m.get("error")) and not m.get("tool_calls")), {})
        title = chat.get("title", "Subtask")
        if child is not None and child.outcome == "stopped":
            text, failed = 'Subtask "%s" was stopped before it finished.' % title, True
        elif answer.get("updatePause"):
            text, failed = ('Subtask "%s" (id %s) was paused for an app update before finishing. Send it message_subtask '
                            '(for example "Continue") to let it carry on.' % (title, child_id)), False
        elif answer.get("stepLimit"):
            report = next((m.get("content") for m in reversed(chat.get("messages") or []) if m.get("stepReport") and m.get("content")), "")
            text = ('Subtask "%s" (id %s) used all its steps for this reply (the limit in Settings) and stopped before finishing.'
                    % (title, child_id))
            if report:
                text += " Its progress report:\n\n" + report[:SUBTASK_RESULT_CHARS]
            text += ('\n\nUpdate the plan and progress files from this, then send it message_subtask ("Continue", with any '
                     "corrections) to carry on where it stopped, or start a new subtask for what is left.")
            failed = False
        elif answer.get("error") and not answer.get("content"):
            text, failed = 'Subtask "%s" failed: %s' % (title, answer["error"]), True
        else:
            body = answer.get("content") or "(no answer)"
            if len(body) > SUBTASK_RESULT_CHARS:
                body = body[:SUBTASK_RESULT_CHARS] + "\n[... %d more characters in the subtask chat]" % (len(body) - SUBTASK_RESULT_CHARS)
            text, failed = 'Subtask "%s" (id %s) finished. Its answer:\n\n%s' % (title, child_id, body), False
        wt = chat.get("worktree")
        if wt:  # commit what the helper changed on its branch, and tell the parent how to merge it
            try:
                text += "\n\n" + worktrees.finish(wt["path"], wt["branch"], wt["base"], title)
            except gittools.GitError as e:
                text += "\n\nIts worktree changes couldn't be committed: %s" % e
        if chat.get("untrusted"):  # what it read can carry untrusted content back into this chat
            self.absorb_untrusted(child_id)
        return text, failed

    def run_tool_call(self, call):
        srv = self.srv
        name, args = parse_call(call)
        display = (args.get("path") or args.get("source") or args.get("model") or args.get("query") or args.get("url")
                   or args.get("pattern") or args.get("contains") or args.get("title") or args.get("message") or args.get("repo") or "")
        if name == "read_skill_file":
            display = "%s/%s" % (args.get("skill") or "?", str(args.get("path") or ".").lstrip("./") or ".")
        if name == "search_files" and args.get("contains"):
            display = '"%s"%s' % (args["contains"], (" in " + args["path"]) if args.get("path") else "")
        message = {"role": "tool", "tool_name": name, "content": "", "display": str(display), "_running": True}
        if name in ("copy_path", "move_path") and args.get("destination"):  # where the file is now (for Preview)
            message.update(display="%s → %s" % (args.get("source") or "", args["destination"]), target=str(args["destination"]))
        idx = self.add(message)
        started, denied = time.time(), False
        self.current_tool = name; self.d["toolCalls"] += 1
        undo.set_context(self.chat_id, self.run_id, self.parent.run_id if self.parent else None)  # for "Undo this reply" and Changes
        gittools.set_cancel(self.cancelled)  # Git calls end as soon as Stop is pressed
        try:
            if self.plan and name not in srv.READ_ONLY_TOOLS and not (name in srv._mcp_names and srv._mcp_names[name][2]):
                raise srv.ToolError("Plan mode: nothing can be changed yet. Finish the plan; the user will ask you to carry it out.")
            if name in srv.REVIEWED_TOOLS:
                chat = srv.saved_tool_config(self.chat_id)
                if capabilities.policy(chat)["editMode"] == "auto":
                    out = srv.run_tool(chat, name, args)
                else:
                    prepared = srv.prepare_write(self.chat_id, name, args)
                    self.update(idx, display=prepared["path"], _approval={"path": prepared["path"]})
                    data = {k: v for k, v in prepared.items() if k != "token"}
                    ok = self.wait_approval("write", data)
                    self.update(idx, _approval=None)
                    if not ok:
                        srv.cancel_write(self.chat_id, prepared["token"])
                        raise Denied("The write was cancelled." if self.cancelled.is_set() else "The user denied this change.")
                    out = srv.run_approved_write(self.chat_id, prepared["token"])
            elif name == "set_session_model":
                r = srv.change_session_model(self.chat_id, args)
                if r.get("needsApproval"):
                    self.update(idx, _modelApproval={"model": r["model"]})
                    data = {k: r.get(k) for k in ("model", "previous", "reason", "capabilities", "warnings")}
                    ok = self.wait_approval("model", data)
                    self.update(idx, _modelApproval=None)
                    if not ok:
                        srv.cancel_write(self.chat_id, r["approvalToken"])
                        raise Denied("The model change was cancelled." if self.cancelled.is_set() else "The user denied the model change.")
                    r = srv.change_session_model(self.chat_id, args, r["approvalToken"])
                out = r["content"]
                if r.get("model"):
                    with self.lock:
                        self.chat["model"] = r["model"]
                    self.set_status(self.status)  # tells windows about the new model
            elif name in ("web_search", "web_fetch"):
                out = self.run_web_tool(idx, name, args)
            elif name == "message_parent":
                out = self.message_parent(idx, args)
            elif name == "message_subtask":
                out = self.message_subtask(idx, args)
            elif name == "set_subtask_mode":
                out = self.set_subtask_mode(idx, args)
            elif name == "rename_subtask":
                out = self.rename_subtask(idx, args)
            elif name == "read_subtask":
                out = self.read_subtask(idx, args)
            elif name == "list_subtasks":
                out = self.list_subtasks(idx)
            elif name == "update_tasks":
                out = self.update_tasks(idx, args)
            elif name == "ask_user":
                out = self.ask_user(idx, args)
            elif name == "start_process":
                out = self.start_process(idx, args)
            elif name == "process_output":
                out = self.process_output(idx, args)
            elif name == "stop_process":
                out = self.stop_process(idx, args)
            elif name == "read_terminal":
                out = self.read_terminal(idx, args)
            elif name.startswith("browser_"):
                out = self.browser_tool(idx, name, args)
            elif name.startswith("mcp_"):
                out = self.mcp_tool(idx, name, args)
            elif name == "list_chats":
                out = self.list_other_chats(idx)
            elif name == "message_chat":
                out = self.message_chat(idx, args)
            elif name == "delete_subtask":
                out = self.delete_subtask(idx, args)
            elif name == "wait_subtasks":
                self.update(idx, display="Waiting for subtasks")
                out = self.wait_subtasks(args)
            elif name in ("read_memory", "save_memory"):
                chat = srv.saved_tool_config(self.chat_id)
                pol = capabilities.policy(chat)
                if not pol["memory"] or (name == "save_memory" and not pol["saveMemory"]):
                    raise srv.ToolError("Memory notes are kept by the main chat: tell it what to save." if pol["memory"]
                                        else "Memory is off for this session.")
                if name == "read_memory":
                    out = srv.read_memory_tool(chat)
                else:
                    scope = srv.memory_scope(chat, args.get("scope"))
                    self.update(idx, display=str(args.get("note") or "")[:200])
                    if pol["askMemory"] or self.plan:  # a web page must not plant lasting instructions
                        self.ask(idx, {"title": "Save this to memory?", "detail": str(args.get("note") or ""),
                                       "why": "This chat has read web content, so saving memory needs your approval."},
                                 "The user didn't allow saving this note.")
                    out = projects.add_note(srv.data_root(), scope, args.get("note"), args.get("replace"))
            elif name == "run_command":
                chat = srv.saved_tool_config(self.chat_id)
                plan = commands.prepare(chat, args, srv.load_config().get("allowedCommands") or [])
                self.update(idx, display=plan["line"])
                pol = capabilities.policy(chat)
                if pol["mode"] != "bypass" and (not plan["allowedBy"] or pol["askEveryCommand"]):
                    why = ("This command isn't on your allowed list (Settings > Commands). It runs with your Windows account and can reach anything you can."
                           if not plan["allowedBy"] else "This chat is in Manual mode, so every command asks first." if pol["mode"] == "manual"
                           else "This chat has read web content, so every command needs your approval.")
                    self.ask(idx, {"title": "Run this command?", "detail": "Folder: %s\nCommand: %s\nTime limit: %ds" % (plan["cwd"], plan["line"], plan["timeout"]),
                                   "why": why}, "The user didn't allow this command.")
                out = commands.execute(plan, self.cancelled)
                undo.record(srv.data_root(), "command", path=plan["line"])
            elif name in gittools.REVIEWED:  # commit / merge / push / pull request: the user approves each one
                data, record = gittools.prepare(srv.saved_tool_config(self.chat_id), name, args)
                if capabilities.policy(srv.saved_tool_config(self.chat_id))["askGit"]:  # Bypass: no approval
                    self.ask(idx, data, "The user didn't approve this.")
                out = gittools.execute(srv.saved_tool_config(self.chat_id), name, args, record)
                undo.record(srv.data_root(), "git", path=name.replace("_", " "))
            else:
                chat = srv.saved_tool_config(self.chat_id)
                if name in capabilities.GATED_FILE_OPS and capabilities.policy(chat)["askFileOps"]:
                    detail = "\n".join("%s: %s" % (k, v) for k, v in args.items() if k in ("path", "source", "destination", "trash_id"))
                    self.ask(idx, {"title": ACTION_TITLES.get(name, "Allow this action?"), "detail": detail, "why": MANUAL_WHY},
                             "The user denied this action.")
                    chat = srv.saved_tool_config(self.chat_id)  # permissions may have changed while waiting
                out = srv.run_tool(chat, name, args)
            if name in CHANGING_TOOLS:
                self.update(idx, content=out, _running=None, runId=self.run_id)  # the window offers "Undo this reply"
            else:
                self.update(idx, content=out, _running=None)
        except Denied as e:
            denied = True
            self.update(idx, content=str(e), isError=True, _running=None)
        except (srv.ToolError, web.WebError, gittools.GitError, commands.CommandError, projects.ProjectError, ValueError, OSError) as e:
            self.update(idx, content="Error: %s" % e, isError=True, _running=None)
        finally:
            undo.set_context(None, None)
            gittools.set_cancel(None)
            self.current_tool = None
            with self.lock:
                m = self.chat["messages"][idx] if idx < len(self.chat["messages"]) else {}
                size, failed = len(str(m.get("content") or "")), bool(m.get("isError"))
                if failed and not denied:  # see check_failures
                    self.fail_streak.append("%s %s: %s" % (name, str(m.get("display") or "")[:150], " ".join(str(m.get("content") or "").split())[:300]))
                elif not failed:
                    self.fail_streak = []
            srv.diag("tool", name=name, ms=int((time.time() - started) * 1000), resultTokens=size // context_budget.CHARS_PER_TOKEN,
                     error=failed and not denied, denied=denied, plan=self.plan, subtask=self.parent is not None)

    def ask_user(self, idx, args):
        """A question for the user, with optional choices; waits for the answer (or a message typed in the chat)."""
        srv = self.srv
        if self.chat.get("parentId"):
            raise srv.ToolError("Subtasks ask the main chat instead: message_parent with wait_for_reply.")
        question = str(args.get("question") or "").strip()
        if not question or len(question) > 2000:
            raise srv.ToolError("A question of 1-2,000 characters is required.")
        options = args.get("options") or []
        options = [options] if isinstance(options, str) else options if isinstance(options, list) else []
        options = list(dict.fromkeys(str(o).strip()[:200] for o in options if str(o).strip()))[:6]
        self.update(idx, display=question[:160], _question={"question": question, "options": options})
        try:
            answer = self.wait_approval("question", {"question": question, "options": options})
        finally:
            self.update(idx, _question=None)
        if self.cancelled.is_set():
            raise Denied("Stopped before the user answered.")
        if answer:
            self.update(idx, answer=answer)
            return "The user answered: " + answer
        return ("The user didn't answer (skipped, or no answer within 30 minutes). Continue with your best judgement and "
                "say what you assumed.")

    def ask(self, idx, data, denied_text):
        """Ask the user to approve a gated action; raises Denied unless they allow it."""
        self.update(idx, _actionApproval={"title": data["title"]})
        ok = self.wait_approval("action", data)
        self.update(idx, _actionApproval=None)
        if not ok:
            raise Denied("The action was cancelled." if self.cancelled.is_set() else denied_text)

    def run_web_tool(self, idx, name, args):
        srv = self.srv
        chat = srv.saved_tool_config(self.chat_id)
        if not capabilities.policy(chat)["webSearch"]:
            raise srv.ToolError("Web search is off for this session.")
        if name == "web_search":
            out, urls = web.search(srv.cloud_post, args.get("query"), args.get("max_results", 5))
            source = 'search: "%s"' % str(args.get("query"))[:120]
        else:
            url = web.valid_url(args.get("url"))  # web search on: any page opens without asking
            out, urls = web.fetch(srv.cloud_post, url)
            urls = [url]  # links found on the page stay unapproved
            source = "page: %s" % url[:200]
        flag = srv.mark_untrusted(self.chat_id, source, urls)
        with self.lock:
            self.chat["untrusted"] = flag
            self.publish({"type": "untrusted", "untrusted": flag})
        return out


FILE_CHANGES = {"write_file", "edit_file", "copy_path", "move_path", "delete_path", "restore_path"}


def _norm_path(p):
    p = str(p or "").strip().strip('"')
    if " → " in p:  # copy/move: where the file is now
        p = p.split(" → ")[-1]
    return os.path.normcase(os.path.normpath(p)) if p else ""


HISTORY_NOTE = re.compile(r"^\s*\[\d+ characters, sent earlier; read the file to see its current text\]\s*$")


OUTPUT_TOOLS = {"run_command", "process_output", "read_terminal", "start_process"}
KEEP_OUTPUT_STEPS = 3      # command output from the newest tool steps is sent in full; older output is shortened
SHORT_OUTPUT_CHARS = 2000  # output longer than this is shortened once it is older
OUTPUT_TAIL_CHARS = 1500   # ... to its first two lines (the command and its exit code) and its end


def shorten_output(text):
    """Old command output in requests (1.22.2): the command line, its exit code and the end of the output. In the 1.22
    comparison test, npm, lint and test logs were a quarter of all input tokens, re-sent long after they mattered."""
    if len(text) <= SHORT_OUTPUT_CHARS:
        return text
    lines = text.splitlines()
    head = "\n".join(lines[:2])
    tail = text[-OUTPUT_TAIL_CHARS:]
    tail = tail[tail.find("\n") + 1:] if "\n" in tail else tail
    return "%s\n[... earlier output not repeated (%d characters); run the command again if you need it]\n%s" % (
        head, len(text) - len(head) - len(tail), tail)


OMITTED = {"role": "omitted"}  # stands in for a message left out of requests (context_budget skips it; indexes stay put)


def bad_write(call):
    """A write the model must never see as an example: no file text (refused since 1.21.2), or the note that
    1.17.1-1.21.1 put in place of old file text (which models copied into files)."""
    name, args = parse_call(call)
    if name == "write_file":
        return not isinstance(args.get("content"), str) or bool(HISTORY_NOTE.match(args["content"]))
    if name == "edit_file":
        return not isinstance(args.get("new_text"), str) or bool(HISTORY_NOTE.match(args["new_text"]))
    return False


def lighten(history):
    """The history as sent to the model (the chat itself keeps everything):
    - write and edit calls keep their whole text. Models copy the shape of earlier calls: when older writes carried a
      short note instead of their text (1.17.1-1.21.1), models wrote that note into files; when the text was left out
      (1.21.2), they sent writes with no content, 1,218 times in a row in one subtask;
    - bad writes (bad_write) and their results are left out once a newer step exists, so no bad call is there to copy
      (the newest step keeps them, so the model sees what failed);
    - file reads marked stale (Run.mark_stale_reads) carry a note instead of their old content;
    - command output older than the newest KEEP_OUTPUT_STEPS tool steps is shortened (shorten_output).
    A message changes only once, as it ages, so the start of the request stays the same for Ollama's cache."""
    steps = [i for i, m in enumerate(history) if m.get("role") == "assistant" and m.get("tool_calls")]
    for i in steps[:-1]:
        m, calls = history[i], history[i]["tool_calls"]
        bad = [k for k, c in enumerate(calls) if bad_write(c)]
        if not bad:
            continue
        j = i + 1
        while j < len(history) and history[j].get("role") == "tool":
            j += 1
        results = list(range(i + 1, j))
        if len(results) != len(calls) or any(history[r].get("tool_name") != parse_call(c)[0] for r, c in zip(results, calls)):
            continue  # results not one per call (a stopped step): leave it as it is
        keep = [k for k in range(len(calls)) if k not in bad]
        if keep:
            history[i] = dict(m, tool_calls=[calls[k] for k in keep])
        elif (m.get("content") or "").strip():
            history[i] = {k: v for k, v in m.items() if k != "tool_calls"}
        else:
            history[i] = dict(OMITTED)
        for k in bad:
            history[results[k]] = dict(OMITTED)
    cutoff = steps[-KEEP_OUTPUT_STEPS] if len(steps) >= KEEP_OUTPUT_STEPS else 0
    for i in range(cutoff):
        m = history[i]
        if m.get("role") == "tool" and m.get("tool_name") in OUTPUT_TOOLS and len(str(m.get("content") or "")) > SHORT_OUTPUT_CHARS:
            history[i] = dict(m, content=shorten_output(str(m["content"])))
    for i, m in enumerate(history):
        if m.get("role") == "tool" and m.get("stale"):
            history[i] = dict(m, content="[An older read of %s, left out: the file was read or changed again later in this chat.]"
                              % (m.get("display") or "this file"))
    return history


def _timed_out(e):
    """A network timeout, raised directly or wrapped by urllib."""
    return isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)


def user_message(text, images=None, docs=None):
    """A message from you, checked: its text, pictures (base64) and documents (their text, read by the window)."""
    images, docs = images or [], docs or []
    if not isinstance(text, str) or not isinstance(images, list) or not isinstance(docs, list):
        raise RunError("Invalid message.")
    if len(images) > MAX_IMAGES or not all(isinstance(i, str) and 0 < len(i) <= MAX_IMAGE_CHARS for i in images):
        raise RunError("Attach at most %d images." % MAX_IMAGES)
    if len(docs) > MAX_DOCUMENTS or not all(isinstance(d, dict) and isinstance(d.get("text"), str) and len(d["text"]) <= 300_000 for d in docs):
        raise RunError("Attach at most %d documents." % MAX_DOCUMENTS)
    if not text.strip() and not images and not docs:
        raise RunError("The message is empty.")
    message = {"role": "user", "content": text}
    if images:
        message["images"] = images
    if docs:
        message["attachments"] = [{"name": str(d.get("name") or "file")[:200], "text": d["text"],
                                   "chars": len(d["text"]), "note": str(d.get("note") or "")[:300]} for d in docs]
    return message


def parse_call(call):
    """(tool name, arguments dict) from an Ollama tool call, tolerating JSON-string arguments."""
    fn = (call or {}).get("function") or {}
    args = fn.get("arguments") or {}
    if isinstance(args, str):
        try: args = json.loads(args)
        except ValueError: args = {}
    return str(fn.get("name") or ""), (args if isinstance(args, dict) else {})
