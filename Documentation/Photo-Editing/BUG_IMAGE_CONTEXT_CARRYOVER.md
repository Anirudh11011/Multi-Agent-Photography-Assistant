# Bug: an attached photo hijacked every later question in the conversation

| | |
|---|---|
| **Status** | Fixed, `PROMPT_VERSION` `2026-12-03.1` |
| **Found in** | System testing (end-to-end, through the Streamlit UI), by exploratory testing |
| **Defect type** | Conversation-state carry-over and routing logic |
| **Severity** | Medium: the answer was usable, but only because the model recovered |
| **Area** | `app/agents/pipeline.py` (image branch routing), `app/agents/prompts.py` (`IMAGE_ROUTER_SYSTEM`), `app/ui/chat.py` |
| **Regression test** | `evals/run_image_routing.py` |

---

## 1. How it was found

**Phase: system testing.** The photo-editing feature had passed its component checks:
each edit function, the MCP server, Agent 2 alone, and single-turn runs of the full
graph (see [CHANGES.md](CHANGES.md#how-it-was-tested)). Every one of those tests used
**one message per photo**.

The bug was found while using the finished app end to end, with a realistic
conversation that left the happy path. No test script asked for this. It was
exploratory testing: what does a real user do after editing their photo? They change
the subject.

No unit or component test could have caught it. Each part did exactly what it was
designed to do. The defect was in how they combined across turns.

### Steps to reproduce (before the fix)

1. Start a new conversation and attach a photo of a **sunset over a highway**.
2. Send *"increase the brightness"*. The photo is edited correctly.
3. In the same conversation, send *"how do I take a photo of green mountains on a
   rainy day?"*

**Expected:** camera-settings advice for rainy green mountains, from the normal
sources (archive or web), with no mention of the sunset photo.

**Actual:** the answer began *"what you are asking about is not present in the image,
you would have to change your settings completely"*, then gave reasonable settings for
the mountain scene. The trace showed `image_router → image_agent`: the vision model had
answered a non-photo question with the sunset photo in front of it.

## 2. Root cause

Three design decisions combined. Each was reasonable alone.

1. **The photo is attached to the conversation, not to a message.** `chat["image"]`
   stays on the conversation, and `answer_turn` sends it with **every** later turn.
   This is deliberate: it is what lets "a bit brighter still" work three turns later.

2. **Any turn with a photo went down the image branch.** `route_start` checked one
   thing:

   ```python
   return "image_router" if state.get("image_url") else "triage"
   ```

   So the moment a photo was attached, `triage` (the text path) was unreachable for the
   rest of the conversation.

3. **The router had no "not about the photo" answer.** `IMAGE_ROUTER_SYSTEM` could only
   say `EDIT` or `ASK`, and anything unclear became `ASK`. The mountain question was
   "not an edit", so it became `ASK`. `image_agent`'s prompt then told the vision model
   *"The photographer has attached one photo and asked about it."* The model did its
   best to connect an unrelated question to the sunset. That is where *"not present in
   the image"* came from.

### Why "it gave the right answer anyway" was not good enough

The result looked acceptable, but it depended on the vision model recovering by
itself. The app's logic did not guarantee it.

| Risk | Why it matters |
|---|---|
| **The text path's guardrails were bypassed** | On the image branch there is no triage scope check (smalltalk / outside photography), no supervisor grading of sources, and no refusal when nothing reliable is found. The answer came from the vision model's own memory. |
| **Wrong advice** | The model can carry the photo's light, colour or EXIF into advice for a different scene. |
| **Accidental edits** | A message meant for another topic, such as "make it more dramatic", could be routed `EDIT` and change the user's photo. |
| **Cost and latency** | Every unrelated turn sent the image to the vision model. |

## 3. Thinking: options considered

| Option | Verdict |
|---|---|
| **Drop the photo after the turn it was sent with** | Rejected. It breaks the feature: follow-ups like "a bit more" and "what about the ISO?" need the photo. |
| **Rely on the "Remove image" button** | Rejected as the fix. The button is only available before the first message, and users should not have to manage context by hand. |
| **Keyword rules** ("photo", "image", "it" → photo) | Rejected. They are brittle: "how do I shoot **it** at night?" can mean either. |
| **Show the router the photo itself** | Rejected. A vision call on every turn just to route costs too much and is slow. |
| **Add a third route, `OTHER`, to the existing router** | **Chosen.** It is one cheap text-model call that the app already makes, and `OTHER` can hand the turn to `triage`, so it gets every guardrail of the text path. |

### The weak point of a text-only router

The router never sees the photo. Take "how should I shoot **the sky** next time?" With
a sunset attached, that is about the photo, but the router cannot know the photo has a
sky in it. It also only sees *recent* history (`format_history` trims old turns), so
after a long detour it can lose track of the photo entirely.

The answer is a **two-line summary of the photo**, written once when the photo is
first used and kept on the conversation. The router gets it on every turn. That costs
one vision call per photo instead of one per turn.

## 4. Solution implemented

```
START ─ photo attached? ─no──► triage → … (text ladder)
            │ yes
            ▼
   [image_summarizer]  first turn with this photo only; the note is kept on the chat
            ▼
      image_router ──ask───► image_agent ─────────────► validate
            │ ──edit──► image_analyst → image_editor ──► validate
            │ ──other─► triage → scope check → graded sources → agent_1/2 → validate
                                  └─ smalltalk / outside → redirect
                                  └─ nothing reliable   → refuse
```

| Change | Where |
|---|---|
| New `image_summarizer` node. A vision call writes two lines (line 1 subject and setting, line 2 light, colours, mood). It runs only when the conversation's photo has no summary yet. If it fails, the turn continues without one. | `app/agents/pipeline.py`, `IMAGE_SUMMARY_SYSTEM` / `image_summary_messages` / `parse_image_summary` in `app/agents/prompts.py` |
| The summary is stored as `chat["image"]["summary"]`, per conversation. A new upload replaces `chat["image"]`, so a new photo gets a new summary. It is also recorded in the turn metadata in `conversations.db`. | `app/ui/chat.py` |
| The router answers **EDIT, ASK or OTHER**. It receives `<photo_summary>`, `<previous_route>`, the history and the message. | `IMAGE_ROUTER_SYSTEM`, `image_router_messages`, `parse_image_route` |
| `OTHER` → `triage`. The text ladder's stages are now built on photo turns too, so an `OTHER` turn has sources to climb. | `route_after_image_router`, `initial_state` |
| The previous turn's route is kept as `chat["image"]["last_intent"]` and passed to the router as `<previous_route>`. | `app/ui/chat.py`, `previous_intent` in `AgentState` |
| An `EDIT` with no working copy is downgraded to `ASK` after the router call, so `OTHER` is still detected in that case. | `image_router` |
| Trace labels show the summary and the route in plain words. A turn routed `OTHER` is recorded with the text model, not the vision model. | `app/ui/chat.py`, `app/ui/theme.py` |

Unreadable router output still becomes `ASK`. A misread never edits the photo and never
drops photo context the user wanted.

## 5. Problem found while fixing: the first attempt routed 7 of 8 correctly

The first version had only the summary and the three-way router. A live multi-turn run
on `static/aurora.jpg` failed one message:

| Turn | Expected | Got |
|---|---|---|
| "how do I take a photo of green mountains on a rainy day?" | OTHER | OTHER ✓ |
| **"what ISO should I use for that?"** | **OTHER** | **ASK ✗** |

The vision model then answered *"For the aurora landscape in your photo, the ISO is
likely much higher…"*. It was the original bug, one turn later.

**Why:** this was the summary working against us. The test photo is a *snowy mountain
landscape with a green aurora*, and the question followed a turn about *green
mountains*. The follow-up "that" gave the router nothing new, the summary overlapped,
and the rule "when unsure, ASK" decided it. The prompt line "'that' refers to the
previous turn" was too vague for the 20B router model to act on.

**Fix:** give the router a concrete signal instead of asking it to infer one from the
history. The route of the previous turn is passed as `<previous_route>`, with the rule:
*a short follow-up that names no new subject takes the same side as the previous turn.*
After that change, the same conversation and two extra follow-ups all routed correctly.

## 6. Verification

`evals/run_image_routing.py` plays one conversation against the live graph, with the
photo attached throughout:

| # | Message | Route | Path taken |
|---|---|---|---|
| 1 | increase the brightness by 10% | EDIT ✓ | summarizer → router → analyst → editor → validate |
| 2 | how do I take a photo of green mountains on a rainy day? | OTHER ✓ | router → **triage → ladder** |
| 3 | what ISO should I use for that? | OTHER ✓ | router → triage → ladder |
| 4 | and if it gets darker? | OTHER ✓ | router → triage → ladder |
| 5 | thanks! | OTHER ✓ | router → triage → **redirect (smalltalk)** |
| 6 | write me a pasta recipe | OTHER ✓ | router → triage → **redirect (outside scope)** |
| 7 | ok back to my photo, what's in it? | ASK ✓ | router → image_agent → validate |
| 8 | make the sky a bit warmer | EDIT ✓ | router → analyst → editor → validate |
| 9 | a bit more | EDIT ✓ | router → analyst → editor → validate |
| 10 | why does the sky in my shot look green? | ASK ✓ | router → image_agent → validate |

**10/10.** Turns 5 and 6 show the guardrail path working. Before the fix, a pasta recipe
request with a photo attached would have gone to the vision model. Turns 7 to 10 show
the photo still works after six off-topic turns. The summarizer ran only on turn 1.

## 7. Known limits

- **The router is still a model.** It will sometimes misroute a truly ambiguous message
  ("how would this look at night?" right after an unrelated topic). The fallbacks are
  chosen so that a mistake costs as little as possible: unclear → ASK (the vision model
  can still answer), and only a clear instruction is ever EDIT.
- **The summary describes the photo as uploaded.** After heavy edits (for example black
  and white), its colour line is out of date. That is fine for routing, because the
  subject is unchanged, but the summary is not a description of the edited version.
- **One extra vision call per photo** (a few seconds on the first turn with it).
- **The regression test is one conversation.** It catches this bug coming back. It does
  not measure router accuracy in general; a labelled set of ambiguous messages would.

## 8. Lessons

- **Single-turn tests cannot find multi-turn bugs.** Any feature that keeps state on the
  conversation needs at least one test that leaves the topic and comes back.
- **"The answer was right" is not the same as "the system is right."** Check the trace,
  not just the output. Here the trace showed the wrong branch.
- **Every route needs a way out.** A classifier with no "none of these" option forces
  every input into a category that may not fit.
- **Give a small model facts, not inferences.** "The last turn was routed OTHER" worked
  where "work out what 'that' refers to" did not.
