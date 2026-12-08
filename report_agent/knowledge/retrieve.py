"""Role filtering never upgrades confirmation from another role."""

def retrieve_confirmed(store, *, role=None, **scope):
    entries=store.retrieve(**scope)
    return [entry for entry in entries if role is None or entry['role']==role]
