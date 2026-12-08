"""Business-only pending views from an already owned backend session."""


def pending_view(state):
    pending = dict(state.get("pending_skill_proposals", {}))
    legacy = state.get("pending_confirmation")
    if legacy:
        pending.setdefault(legacy["proposal"]["proposal_id"], legacy)
    skills = []
    for item in pending.values():
        proposal = item["proposal"]
        public = {key: proposal[key] for key in ("proposal_id", "name", "description", "prompt") if key in proposal}
        if item.get("prompt"):
            public["prompt"] = item["prompt"]
        public["origin_request_id"] = item.get("origin_request_id")
        skills.append(public)
    semantics = [
        {key: item[key] for key in ("id", "title", "content", "origin_request_id") if key in item}
        for item in state.get("pending_semantic_proposals", {}).values()
    ]
    return {"skills": skills, "semantics": semantics}
