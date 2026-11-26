// Short synthesized cues for live events, a tab-title counter and system notifications
// while the tab is hidden. No audio files: tones are generated with WebAudio, so the
// strict CSP stays intact. Browsers allow sound only after the first click or key.

const STORAGE = "team-sync-sounds";

// cue = [label, notes, group]. A note is [Hz, start, length, wave, endHz, level]; wave
// defaults to "sine", endHz makes a glide. Every cue differs in pitch contour, rhythm AND
// timbre (sine = soft, triangle = round, square = hard/alarm, sawtooth = buzzy) so a
// sound can be recognised without looking.
export const cueGroups = {
  you: "Вам особисто",
  decide: "Потрібне рішення людини",
  flags: "Флаги",
  work: "Хід роботи",
  agents: "Експерти й застрягання",
};

export const cues = {
  message: [
    "Нове повідомлення вам",
    [
      [660, 0, 0.09],
      [880, 0.1, 0.12],
    ],
    "you",
  ],
  urgent: [
    "Термінове повідомлення (тривога)",
    [
      [988, 0, 0.07, "square", null, 0.5],
      [988, 0.11, 0.07, "square", null, 0.5],
      [1319, 0.22, 0.07, "square", null, 0.5],
      [1319, 0.33, 0.14, "square", null, 0.5],
    ],
    "you",
  ],
  answer: [
    "Відповідь експерта на ваше питання",
    [
      [740, 0, 0.1, "triangle"],
      [587, 0.12, 0.1, "triangle"],
      [880, 0.24, 0.2, "triangle"],
    ],
    "you",
  ],
  taken: [
    "У вас забрали роботу / змінили призначення",
    [
      [660, 0, 0.12, "sawtooth", 330, 0.35],
      [330, 0.14, 0.22, "sawtooth", 220, 0.35],
    ],
    "you",
  ],
  assigned: [
    "Вам доручили роботу",
    [
      [523, 0, 0.07, "triangle"],
      [784, 0.08, 0.07, "triangle"],
      [1047, 0.16, 0.07, "triangle"],
      [784, 0.24, 0.12, "triangle"],
    ],
    "you",
  ],
  approval: [
    "Потрібне ваше рішення (підказка, запуск агента)",
    [
      [1568, 0, 0.5, "sine", null, 0.5],
      [784, 0, 0.5, "sine", null, 0.7],
      [1568, 0.32, 0.5, "sine", null, 0.5],
      [784, 0.32, 0.5, "sine", null, 0.7],
    ],
    "decide",
  ],
  hint_decided: [
    "Рішення щодо вашої підказки",
    [
      [988, 0, 0.06, "square", null, 0.35],
      [1319, 0.07, 0.2, "square", null, 0.35],
    ],
    "decide",
  ],
  flag_new: [
    "Новий кандидат у флаги",
    [
      [523, 0, 0.08, "triangle"],
      [659, 0.09, 0.08, "triangle"],
      [784, 0.18, 0.08, "triangle"],
      [1047, 0.27, 0.16, "triangle"],
    ],
    "flags",
  ],
  flag_confirmed: [
    "Флаг підтверджено (фанфари)",
    [
      [523, 0, 0.1, "sawtooth", null, 0.3],
      [659, 0.1, 0.1, "sawtooth", null, 0.3],
      [784, 0.2, 0.1, "sawtooth", null, 0.3],
      [1047, 0.3, 0.5, "sawtooth", null, 0.3],
      [1047, 0.3, 0.5, "sine"],
      [1319, 0.3, 0.5, "sine", null, 0.6],
    ],
    "flags",
  ],
  flag_rejected: [
    "Флаг відхилено / роботу повернуто",
    [
      [440, 0, 0.14, "sawtooth", 392, 0.35],
      [349, 0.15, 0.3, "sawtooth", 262, 0.35],
    ],
    "flags",
  ],
  task_new: [
    "З’явилась нова робота",
    [[880, 0, 0.1, "triangle", 1175]],
    "work",
  ],
  task_claimed: [
    "Хтось узяв роботу",
    [
      [330, 0, 0.05],
      [392, 0.07, 0.07],
    ],
    "work",
  ],
  task_done: [
    "Роботу завершено",
    [
      [523, 0, 0.35, "sine", null, 0.7],
      [659, 0, 0.35, "sine", null, 0.7],
      [784, 0, 0.35, "sine", null, 0.7],
    ],
    "work",
  ],
  handoff: [
    "Роботу передано далі (звільнено)",
    [[660, 0, 0.35, "sine", 294, 0.8]],
    "work",
  ],
  finding: [
    "Нова знахідка чи гіпотеза",
    [[1568, 0, 0.05, "triangle", null, 0.6]],
    "work",
  ],
  artifact: [
    "Опубліковано файл",
    [[300, 0, 0.28, "triangle", 1200, 0.7]],
    "work",
  ],
  challenge_new: [
    "Нове завдання CTF",
    [
      [196, 0, 0.7, "sine"],
      [392, 0.05, 0.6, "sine", null, 0.6],
      [588, 0.1, 0.5, "sine", null, 0.4],
    ],
    "work",
  ],
  joined: [
    "До команди приєднався учасник",
    [
      [587, 0, 0.1, "triangle"],
      [880, 0.11, 0.1, "triangle"],
      [740, 0.22, 0.2, "triangle"],
    ],
    "work",
  ],
  question: [
    "Нове питання до експертів",
    [[587, 0, 0.3, "sine", 880, 0.9]],
    "agents",
  ],
  stalled: [
    "Хтось застряг",
    [
      [110, 0, 0.18, "square", null, 0.5],
      [98, 0.24, 0.3, "square", null, 0.5],
    ],
    "agents",
  ],
};
// Quiet by default: frequent, low-stakes events the user can switch on.
export const quietByDefault = ["finding", "task_claimed", "joined"];

const PRIORITY = [
  "flag_confirmed",
  "approval",
  "urgent",
  "taken",
  "flag_rejected",
  "answer",
  "assigned",
  "hint_decided",
  "flag_new",
  "message",
  "question",
  "stalled",
  "task_done",
  "challenge_new",
  "task_new",
  "handoff",
  "artifact",
  "joined",
  "task_claimed",
  "finding",
];

function load() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE) || "{}");
    return {
      enabled: saved.enabled !== false,
      volume: typeof saved.volume === "number" ? saved.volume : 0.5,
      notify: Boolean(saved.notify),
      off: Array.isArray(saved.off) ? saved.off : [...quietByDefault],
    };
  } catch {
    return {
      enabled: true,
      volume: 0.5,
      notify: false,
      off: [...quietByDefault],
    };
  }
}

export const soundSettings = load();

export function saveSoundSettings() {
  try {
    localStorage.setItem(STORAGE, JSON.stringify(soundSettings));
  } catch {
    // Private windows may refuse storage; settings then last for this tab only.
  }
}

let context = null;
let lastPlayed = 0;

function unlock() {
  if (context) return;
  const Audio = window.AudioContext || window.webkitAudioContext;
  if (!Audio) return;
  context = new Audio();
}
for (const type of ["pointerdown", "keydown"])
  window.addEventListener(type, unlock, { once: true, capture: true });

export function audioReady() {
  return Boolean(context);
}

export function playCue(kind, { force = false } = {}) {
  const cue = cues[kind];
  if (!cue) return;
  if (!force && (!soundSettings.enabled || soundSettings.off.includes(kind)))
    return;
  unlock();
  if (!context) return;
  if (context.state === "suspended") context.resume();
  const now = context.currentTime;
  const gain = context.createGain();
  gain.gain.value = Math.max(0, Math.min(1, soundSettings.volume)) * 0.25;
  gain.connect(context.destination);
  for (const [
    frequency,
    offset,
    length,
    wave = "sine",
    glide = null,
    level = 1,
  ] of cue[1]) {
    const tone = context.createOscillator();
    const envelope = context.createGain();
    tone.type = wave;
    tone.frequency.setValueAtTime(frequency, now + offset);
    if (glide)
      tone.frequency.exponentialRampToValueAtTime(glide, now + offset + length);
    envelope.gain.setValueAtTime(0.0001, now + offset);
    envelope.gain.exponentialRampToValueAtTime(level, now + offset + 0.015);
    envelope.gain.exponentialRampToValueAtTime(0.0001, now + offset + length);
    tone.connect(envelope).connect(gain);
    tone.start(now + offset);
    tone.stop(now + offset + length + 0.02);
  }
}

// ----- attention while the tab is hidden ----------------------------------------------

let unseen = 0;
let baseTitle = document.title;

export function setBaseTitle(title) {
  baseTitle = title;
  renderTitle();
}

function renderTitle() {
  document.title = unseen ? `(${unseen}) ${baseTitle}` : baseTitle;
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    unseen = 0;
    renderTitle();
  }
});

export async function enableNotifications() {
  if (!("Notification" in window)) return false;
  const permission =
    Notification.permission === "default"
      ? await Notification.requestPermission()
      : Notification.permission;
  soundSettings.notify = permission === "granted";
  saveSoundSettings();
  return soundSettings.notify;
}

// signals: [{kind, text}] for one batch of live events; plays the most important cue.
export function signal(signals) {
  if (!signals.length) return;
  const kinds = signals.map((item) => item.kind);
  const top = PRIORITY.find((kind) => kinds.includes(kind));
  const now = Date.now();
  if (top && now - lastPlayed > 1200) {
    lastPlayed = now;
    playCue(top);
  }
  if (document.hidden) {
    unseen += signals.length;
    renderTitle();
    if (
      soundSettings.notify &&
      "Notification" in window &&
      Notification.permission === "granted"
    ) {
      const first = signals.find((item) => item.kind === top) || signals[0];
      try {
        new Notification(baseTitle, {
          body: first.text,
          tag: "team-sync",
          silent: true,
        });
      } catch {
        // Some browsers allow notifications only from a service worker.
      }
    }
  }
}
