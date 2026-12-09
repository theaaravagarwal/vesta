# Event labeling guide (v1)

This guide is for whoever labels clips for the event benchmark: a person or a
model worker. Label only what is visible in the footage. Never label identity,
intent, guilt, clothing, appearance or demographics, and never treat darkness
as "after hours".

## Event types

The VLM path (`evaluation/evaluate.py` manifests) uses these five actions,
with the same definitions as the `observable-v3` prompt:

| Action | Label it when | Not this |
|---|---|---|
| `climbing` | The body is lifted onto or over a wall, fence, gate, vehicle or obstacle, or through a window | Stairs, ramps, stepping off a curb |
| `boundary_entry` | A person passes through a window, or over or through a barrier that is not a normal passage | Walking through a door, gate or doorway that is used normally |
| `access_interaction` | Repeated or forceful pulling, pushing, kicking or prying at a closed door, window, gate or lock | Opening or closing a door once, holding a door, knocking once |
| `object_tampering` | Visible striking, prying, cutting, breaking or damaging an object or fixture | Touching, picking up, putting down or carrying an object |
| `other_observable_event` | Another concrete non-routine physical action: a fall, a fight, throwing something at a window | Standing, walking, talking, gathering, phone use, loading a car |

The interval runs from the first frame that shows the action to the last.
Use whole seconds, and widen by at most 1 s when the start is unclear.

## Hard negatives

A hard negative is a clip where something that looks alert-worthy at a glance
is ordinary. Label it with `events: []` only after checking the whole clip.
Good hard negatives:

- Door opening, closing and entry through a structure (MEVA
  `person_opens_facility_door`, `person_enters_scene_through_structure`).
- Picking up, putting down or carrying heavy objects.
- Opening vehicle doors and trunks, and loading or unloading a vehicle.
- People standing near fences, gates or doors.

If any qualifying action from the table above appears anywhere in the clip,
label it as an event. Don't drop it to keep a negative clean.

## Uncertainty

- Mark a segment `unusable` when people are too small or too dark to judge, or
  when the footage is corrupt. Unusable segments are left out of the manifest.
  They are not counted as negatives.
- Mark `uncertain` when you cannot tell whether an action qualifies. Uncertain
  segments go to a second reviewer.
- Record the lighting as `day`, `dusk`, `night_visible`, `ir` or `thermal`.

## Provenance

Every manifest built with this guide records `label_source` (for example
"MEVA KPF annotations, checked against contact sheets with labeling guide v1")
and the labeler and checker in clip metadata. Development and held-out splits
are separated by camera view, never by time within one view.
