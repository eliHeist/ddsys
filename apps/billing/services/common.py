from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

LINE_FIELDS = ("description", "note", "quantity", "unit_price", "is_lump_sum")


def clean_line(spec):
    """A line spec (dict) checked and normalised. Lump-sum lines keep quantity 1."""
    description = (spec.get("description") or "").strip()
    if not description:
        raise ValidationError("Every line needs a description.")
    quantity = Decimal(spec.get("quantity") or 1)
    unit_price = Decimal(spec.get("unit_price") or 0)
    is_lump_sum = bool(spec.get("is_lump_sum"))
    if is_lump_sum:
        quantity = Decimal(1)
    if quantity <= 0:
        raise ValidationError(f'"{description}": the quantity must be more than 0.')
    if unit_price < 0:
        raise ValidationError(f'"{description}": the price cannot be negative.')
    return {"description": description[:255], "note": (spec.get("note") or "").strip()[:255],
            "quantity": quantity, "unit_price": unit_price, "is_lump_sum": is_lump_sum}


def write_lines(parent, line_model, parent_field, specs):
    """Swap `parent`'s lines for `specs` (checked first)."""
    cleaned = [clean_line(spec) for spec in specs]
    if not cleaned:
        raise ValidationError("Add at least one line.")
    line_model.objects.filter(**{parent_field: parent}).delete()
    line_model.objects.bulk_create(
        [line_model(**{parent_field: parent}, sort_order=i, **spec) for i, spec in enumerate(cleaned)]
    )


def replace_lines(document, line_model, parent_field, specs):
    """Swap a draft's lines for `specs` and recalculate its total."""
    write_lines(document, line_model, parent_field, specs)
    document.recalculate()


def clone_lines(source, line_model, parent_field, target):
    """Copy `source`'s lines (a plan's, a quotation's, a subscription's) onto `target`."""
    line_model.objects.bulk_create([
        line_model(**{parent_field: target}, sort_order=line.sort_order,
                   **{f: getattr(line, f) for f in LINE_FIELDS})
        for line in source.lines.all()
    ])


def copy_lines(source, line_model, parent_field, target):
    """Copy a quotation's or subscription's lines onto a new draft and total it."""
    clone_lines(source, line_model, parent_field, target)
    target.recalculate()


def copy_lines_times(source, line_model, parent_field, target, times):
    """Copy lines for `times` periods at once: quantities (or a fixed amount) multiplied, then total."""
    rows = []
    for line in source.lines.all():
        fields = {f: getattr(line, f) for f in LINE_FIELDS}
        if line.is_lump_sum:
            fields["unit_price"] *= times
            fields["note"] = (f"{fields['note']} · " if fields["note"] else "") + f"{times} periods"
        else:
            fields["quantity"] *= times
        rows.append(line_model(**{parent_field: target}, sort_order=line.sort_order, **fields))
    line_model.objects.bulk_create(rows)
    target.recalculate()


def assert_draft(document):
    if not document.is_draft:
        raise ValidationError(f"{document.label} is {document.get_status_display().lower()}: only drafts can be changed.")


def assert_project_matches(client, project):
    """A client project takes only its client's documents; Dakdot's own projects (no client) take anyone's."""
    if project is not None and project.client_id and project.client_id != client.pk:
        raise ValidationError(f"The project “{project.title}” belongs to {project.client}, not {client}.")


def today():
    return timezone.localdate()


def days_from(start, days):
    return start + timedelta(days=days)
