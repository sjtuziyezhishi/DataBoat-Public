"""Public, field-bound planning diagnostics without SQL or connection details."""


class FieldPlanningError(ValueError):
    def __init__(self, field_id, message, technical_message=None):
        super().__init__(technical_message or message)
        self.field_issues=[{'field_id':field_id,'message':message,'severity':'error'}]
