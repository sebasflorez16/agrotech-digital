"""Señales para la trazabilidad de insumos en cultivos.

- Crear un CropInput: descuenta stock y registra una salida.
- Editar cantidad o insumo: ajusta el stock por la diferencia.
- Eliminar: devuelve el stock y registra una entrada.

Se usan los valores previos capturados en `pre_save` para que la edición
ajuste solo la diferencia (sin doble descuento).
"""
import logging

from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .models import CropInput

logger = logging.getLogger(__name__)


@receiver(pre_save, sender=CropInput)
def _capture_previous_crop_input(sender, instance, **kwargs):
    """Guarda supply/cantidad anteriores para calcular el ajuste en post_save."""
    if not instance.pk:
        return
    old = (
        CropInput.objects.filter(pk=instance.pk)
        .values('supply_id', 'quantity')
        .first()
    )
    instance._previous_supply_id = old['supply_id'] if old else None
    instance._previous_quantity = old['quantity'] if old else 0


def _as_float(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


@receiver(post_save, sender=CropInput)
def registrar_salida_insumo_crop(sender, instance, created, **kwargs):
    """Ajusta inventario al crear o editar un CropInput."""
    from core.traceability import TraceabilityService

    try:
        crop_name = instance.crop.name if instance.crop else ''
        if created:
            TraceabilityService.registrar_salida_insumo(
                instance.supply,
                instance.quantity,
                crop=instance.crop,
                notas=f"Aplicación de insumo al cultivo {crop_name}".strip(),
            )
            return

        old_supply_id = getattr(instance, '_previous_supply_id', None)
        old_qty = _as_float(getattr(instance, '_previous_quantity', 0))
        new_supply = instance.supply
        new_supply_id = new_supply.id if new_supply else None
        new_qty = _as_float(instance.quantity)

        if old_supply_id == new_supply_id:
            delta = new_qty - old_qty
            if delta > 0:
                TraceabilityService.registrar_salida_insumo(
                    new_supply, delta, crop=instance.crop,
                    notas='Ajuste por edición de insumo (aumento)',
                )
            elif delta < 0:
                TraceabilityService.registrar_entrada_insumo(
                    new_supply, -delta, crop=instance.crop,
                    notas='Ajuste por edición de insumo (reducción)',
                )
            return

        # Cambió de insumo: devolver el anterior y descontar el nuevo.
        if old_supply_id and old_qty > 0:
            from inventario.models import Supply
            old_supply = Supply.objects.filter(pk=old_supply_id).first()
            if old_supply:
                TraceabilityService.registrar_entrada_insumo(
                    old_supply, old_qty, crop=instance.crop,
                    notas='Reversión por cambio de insumo',
                )
        if new_supply and new_qty > 0:
            TraceabilityService.registrar_salida_insumo(
                new_supply, new_qty, crop=instance.crop,
                notas='Aplicación de nuevo insumo (cambio)',
            )
    except Exception:
        logger.exception(
            "Error registrando movimiento para CropInput id=%s", instance.pk
        )


@receiver(post_delete, sender=CropInput)
def revertir_salida_insumo_crop(sender, instance, **kwargs):
    """Al eliminar un CropInput, devuelve el stock y registra la entrada."""
    from core.traceability import TraceabilityService

    try:
        if instance.supply_id:
            TraceabilityService.registrar_entrada_insumo(
                instance.supply,
                instance.quantity,
                crop=instance.crop,
                notas='Reversión por eliminación de insumo',
            )
    except Exception:
        logger.exception(
            "Error revirtiendo stock para CropInput id=%s", instance.pk
        )
