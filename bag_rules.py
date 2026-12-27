r"""
Rules for bags and other objects.

For every bag the AI sees, we remember:
  - WHO brought it (the "owner"): the person who was next to it when it first appeared, and the colours of his/her clothes
  - WHERE it rests (the "anchor"), and since when nobody looks after it

and we raise:
  "Abandoned Object"                when the bag stays alone (owner away) for UNATTENDED_SECONDS
  "Object Taken by Another Person"  when somebody picks the bag up and that somebody is NOT the owner
                                    (different person ID AND different clothes colours)

The owner picking up his / her own bag gives NO alert, also when he comes back later (same clothes).
A friend gives NO alert either: somebody who was together with the owner at the bag for COMPANY_SECONDS.
You do not run this file. engine.py uses it.  The numbers below are set from engine.py (from the Rules page).
"""
import math

from appearance import same_person

# These are the defaults. engine.py overwrites them with its own settings.
SETTINGS = {
    "UNATTENDED_SECONDS": 60,   # bag alone this long = "Abandoned Object"   (testing: 15)
    "OWNER_DISTANCE": 0.15,     # a person closer than this (part of the picture width) is "with the bag"
    "OWNER_LEARN_SECONDS": 6,   # the owner is the person who was with the bag in its first seconds
    "REST_SECONDS": 3,          # the bag must lie still this long before a pick-up can be noticed
    "MOVE_DISTANCE": 0.06,      # the bag moved more than this from its place = it was picked up
    "GONE_SECONDS": 1.5,        # the bag disappeared this long = it was picked up (or hidden behind someone)
    "CONFIRM_SECONDS": 3,       # wait this long before deciding: maybe the bag comes back / was only hidden
    "SAME_PERSON": 0.72,        # clothes colours at least this similar = the same person (the owner)
    "COMPANY_DISTANCE": 0.25,   # closer than this to the bag while the owner is there too = together with the owner
    "COMPANY_SECONDS": 20,      # together this long = a friend, who may take the bag
    "SAME_FRIEND": 0.80,        # clothes this similar = the same friend (stricter than for the owner)
    "ALONE_SECONDS": 3,         # the owner must have been away at least this long before a pick-up can be a theft
    "KEEP_SECONDS": 20,         # forget a bag that has been gone this long
}


def gap_to_person(bag, person, width):
    """Distance from the centre of the bag to the box of a person (0 if the bag is inside the box),
    as a part of the picture width."""
    x1, y1, x2, y2 = person["box"]
    dx = max(x1 - bag["x"], 0, bag["x"] - x2)
    dy = max(y1 - bag["y"], 0, bag["y"] - y2)
    return math.hypot(dx, dy) / float(width)


def closest_person(bag, persons, width):
    best, best_gap = None, None
    for person in persons:
        gap = gap_to_person(bag, person, width)
        if best_gap is None or gap < best_gap:
            best, best_gap = person, gap
    return best, best_gap


class BagWatch:
    def __init__(self):
        self.s = dict(SETTINGS)    # every camera has its own numbers
        self.bags = {}             # bag ID -> what we know about it

    # ------------------------------------------------------------------
    def update(self, now, persons, bags, width):
        """persons: [{"id", "box", "x", "y", "sig"}]   (sig = clothes colours, may be None)
        bags:    [{"id", "label", "box", "x", "y", "sig", "seen_now"}]   bags the tracker knows
        Returns a list of events: {"kind": "abandoned" | "taken" | "owner_took", ...}"""
        s = self.s
        events = []
        by_id = {p["id"]: p for p in persons}

        for bag in bags:
            if not bag.get("seen_now"):
                continue
            state = self.bags.get(bag["id"])
            if state is None:
                state = self.bags[bag["id"]] = {
                    "id": bag["id"], "label": bag["label"], "first": now, "seen": now, "x": bag["x"], "y": bag["y"],
                    "box": bag["box"], "owner": None, "owner_sig": None, "owner_text": "", "anchor": None,
                    "rest_since": now, "alone_since": None, "abandoned": False, "pickup": None, "sig": None,
                    "longest_alone": 0.0,
                    "near": None, "company": {}, "company_at": now,
                }
            state["seen"], state["x"], state["y"], state["box"] = now, bag["x"], bag["y"], bag["box"]
            if bag.get("sig"):
                state["sig"] = bag["sig"]

            person, gap = closest_person(state, persons, width)
            if person is not None and gap <= s["OWNER_DISTANCE"]:
                state["near"] = (person["id"], now, person.get("sig"))    # who was next to the bag, and when

            # 1) learn the owner in the first seconds
            if state["owner"] is None and now - state["first"] <= s["OWNER_LEARN_SECONDS"]:
                if person is not None and gap <= s["OWNER_DISTANCE"]:
                    state["owner"] = person["id"]
            if state["owner"] is not None and state["owner_sig"] is None:
                owner = by_id.get(state["owner"])
                if owner and owner.get("sig"):
                    state["owner_sig"] = owner["sig"]
                    state["owner_text"] = owner["sig"].get("text", "")

            self._learn_company(state, persons, width, now)

            # 2) is the bag resting at one place?
            if state["anchor"] is None:
                state["anchor"] = (bag["x"], bag["y"])
                state["rest_since"] = now
            moved = math.hypot(bag["x"] - state["anchor"][0], bag["y"] - state["anchor"][1]) / float(width)
            rested = now - state["rest_since"] >= s["REST_SECONDS"]

            if state["pickup"] is not None:
                # waiting to confirm a pick-up: the bag is back at its place = it was only hidden
                if moved <= s["MOVE_DISTANCE"]:
                    state["pickup"] = None
            elif moved > s["MOVE_DISTANCE"]:
                if rested and person is not None and gap <= s["OWNER_DISTANCE"]:
                    state["pickup"] = {"at": now, "carrier": person["id"], "carrier_sig": person.get("sig")}
                else:                                          # moved without a person = AI jitter: new place
                    state["anchor"] = (bag["x"], bag["y"])
                    state["rest_since"] = now

            # 3) alone?  (only while it rests and nobody is picking it up)
            if state["pickup"] is None and moved <= s["MOVE_DISTANCE"]:
                if self._looked_after(state, persons, width):
                    state["alone_since"] = None
                    state["abandoned"] = False
                else:
                    if state["alone_since"] is None:
                        state["alone_since"] = now
                    alone = now - state["alone_since"]
                    state["longest_alone"] = max(state["longest_alone"], alone)
                    if alone >= s["UNATTENDED_SECONDS"] and not state["abandoned"]:
                        state["abandoned"] = True
                        events.append({"kind": "abandoned", "bag": state, "alone": alone,
                                       "detail": self._abandoned_text(state, alone)})

        # 4) bags that disappeared while somebody was next to them = picked up
        for state in self.bags.values():
            if state["pickup"] is None and now - state["seen"] >= s["GONE_SECONDS"] \
                    and now - state["rest_since"] >= s["REST_SECONDS"] and state["near"] \
                    and state["near"][1] >= state["seen"] - 1.0:
                carrier_id, _, carrier_sig = state["near"]
                state["pickup"] = {"at": now, "carrier": carrier_id, "carrier_sig": carrier_sig}

        # 5) decide pick-ups that waited long enough
        for state in list(self.bags.values()):
            pick = state["pickup"]
            if pick is not None:
                carrier = by_id.get(pick["carrier"])
                if carrier and carrier.get("sig"):
                    pick["carrier_sig"] = carrier["sig"]           # newest colours while the person is visible
                if now - pick["at"] >= s["CONFIRM_SECONDS"]:
                    still_near = carrier is not None and state["anchor"] is not None and \
                        gap_to_person({"x": state["anchor"][0], "y": state["anchor"][1]}, carrier, width) \
                        <= s["OWNER_DISTANCE"]
                    if still_near and now - pick["at"] < s["KEEP_SECONDS"]:
                        continue        # still standing at the place (maybe only hiding the bag): wait more
                    event = self._decide_pickup(state, pick, now)
                    if event:
                        events.append(event)
                    del self.bags[state["id"]]
                    continue
            if now - state["seen"] > s["KEEP_SECONDS"]:
                del self.bags[state["id"]]
        return events

    # ------------------------------------------------------------------
    def _learn_company(self, state, persons, width, now):
        """Friends: people who are at the bag at the same time as the owner."""
        passed, state["company_at"] = min(1.5, now - state["company_at"]), now
        near = [p for p in persons if gap_to_person(state, p, width) <= self.s["COMPANY_DISTANCE"]]
        if state["owner"] is None or state["owner"] not in [p["id"] for p in near]:
            return
        for person in near:
            if person["id"] != state["owner"]:
                friend = state["company"].setdefault(person["id"], {"seconds": 0.0, "sig": None})
                friend["seconds"] += passed
                friend["sig"] = person.get("sig") or friend["sig"]

    def _is_friend(self, state, carrier, carrier_sig):
        for number, friend in state["company"].items():
            if friend["seconds"] < self.s["COMPANY_SECONDS"]:
                continue
            if number == carrier or (friend["sig"] and carrier_sig and
                                     same_person(friend["sig"], carrier_sig) >= self.s["SAME_FRIEND"]):
                return True
        return False

    def _looked_after(self, state, persons, width):
        """Owner known: only the owner counts (a stranger standing next to it does not "look after" it).
        Owner not known: anybody next to it counts."""
        s = self.s
        for person in persons:
            if gap_to_person(state, person, width) > s["OWNER_DISTANCE"]:
                continue
            if state["owner"] is None:
                return True
            if person["id"] == state["owner"]:
                return True
            if state["owner_sig"] and person.get("sig") and \
                    same_person(state["owner_sig"], person["sig"]) >= s["SAME_PERSON"]:
                state["owner"] = person["id"]                     # the tracker gave the owner a new ID
                return True
        return False

    def _decide_pickup(self, state, pick, now):
        s = self.s
        carrier_sig = pick.get("carrier_sig")
        is_owner = pick["carrier"] == state["owner"]
        likeness = None
        if not is_owner and state["owner_sig"] and carrier_sig:
            likeness = same_person(state["owner_sig"], carrier_sig)
            is_owner = likeness >= s["SAME_PERSON"]
        if is_owner:
            return {"kind": "owner_took", "bag": state}
        if self._is_friend(state, pick["carrier"], carrier_sig):
            return {"kind": "friend_took", "bag": state}
        alone = state["longest_alone"]
        if alone < s["ALONE_SECONDS"]:
            return None        # the owner was still there: usually two people crossed and the AI mixed them up
        if state["owner"] is None and alone < s["UNATTENDED_SECONDS"]:
            return None        # nobody saw who brought it, and it was not left alone long: no reason to alarm
        carrier_text = carrier_sig.get("text") if carrier_sig else ""
        who = "a person" + (f" ({carrier_text})" if carrier_text else "")
        if state["owner"] is not None:
            owner = "the owner" + (f" ({state['owner_text']})" if state["owner_text"] else "")
            reason = f"{owner} was away" + (f" {alone:.0f} s" if alone >= 1 else "")
        else:
            reason = f"it was left alone {alone:.0f} s, owner unknown"
        if likeness is not None:
            reason += f"; clothes match with owner {likeness * 100:.0f}%"
        detail = f"{state['label']} picked up by {who}; {reason}"
        return {"kind": "taken", "bag": state, "carrier": pick["carrier"], "carrier_sig": carrier_sig,
                "detail": detail}

    @staticmethod
    def _abandoned_text(state, alone):
        if state["owner"] is not None:
            owner = "the owner" + (f" ({state['owner_text']})" if state["owner_text"] else "")
            return f"{state['label']} alone for {alone:.0f} s, {owner} went away"
        return f"{state['label']} alone for {alone:.0f} s, nobody near it"
