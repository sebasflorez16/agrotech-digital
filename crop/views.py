from django.shortcuts import render, get_object_or_404
from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from core.permissions import IsAdminOrReadOnly
from rest_framework.decorators import action
from .models import CropType, CropVariety, Crop, CropStage, CropProgressPhoto, CropInput, CropEvent, CropCatalog, PhenologicalStage, CropCycle
from .serializers import (
    CropTypeSerializer, CropVarietySerializer, CropSerializer, CropStageSerializer,
    CropProgressPhotoSerializer, CropInputSerializer, CropEventSerializer,
    CropCatalogSerializer, CropCatalogListSerializer, PhenologicalStageSerializer,
    CropCycleSerializer, IndexInterpretationSerializer
)
from parcels.models import TenantScopedModelMixin

# Create your views here.

class CropTypeViewSet(TenantScopedModelMixin, viewsets.ModelViewSet):
    queryset = CropType.objects.all()
    serializer_class = CropTypeSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    # Permite crear uno o varios tipos de cultivo en una sola petición POST
    # Si el body es una lista, usa many=True en el serializer
    def create(self, request, *args, **kwargs):
        is_many = isinstance(request.data, list)
        serializer = self.get_serializer(data=request.data, many=is_many)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=201, headers=headers)

class CropVarietyViewSet(TenantScopedModelMixin, viewsets.ModelViewSet):
    serializer_class = CropVarietySerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get_queryset(self):
        qs = CropVariety.objects.select_related('crop_type').all()
        crop_type = self.request.query_params.get('crop_type')
        if crop_type:
            qs = qs.filter(crop_type_id=crop_type)
        return qs

class CropViewSet(TenantScopedModelMixin, viewsets.ModelViewSet):
    queryset = Crop.objects.all()
    serializer_class = CropSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

class CropStageViewSet(TenantScopedModelMixin, viewsets.ModelViewSet):
    queryset = CropStage.objects.all()
    serializer_class = CropStageSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

class CropProgressPhotoViewSet(TenantScopedModelMixin, viewsets.ModelViewSet):
    queryset = CropProgressPhoto.objects.all()
    serializer_class = CropProgressPhotoSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

class CropInputViewSet(TenantScopedModelMixin, viewsets.ModelViewSet):
    queryset = CropInput.objects.all()
    serializer_class = CropInputSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get_queryset(self):
        qs = super().get_queryset()
        crop = self.request.query_params.get('crop')
        if crop:
            qs = qs.filter(crop_id=crop)
        return qs

    def perform_create(self, serializer):
        """Crea el insumo y, si viene del inventario, registra la salida y
        descuenta el stock de forma atómica."""
        from decimal import Decimal, InvalidOperation

        from django.contrib.contenttypes.models import ContentType
        from django.db import transaction

        from inventario.models import InventoryMovement, Supply

        with transaction.atomic():
            crop_input = serializer.save()
            supply = crop_input.supply
            if not supply:
                return

            try:
                qty = Decimal(str(crop_input.quantity or 0))
            except (InvalidOperation, TypeError, ValueError):
                qty = Decimal('0')

            supply = Supply.objects.select_for_update().get(pk=supply.pk)
            previous = supply.quantity or Decimal('0')
            supply.quantity = previous - qty
            supply.save(update_fields=['quantity'])

            tenant = getattr(self.request, 'tenant', None)
            InventoryMovement.objects.create(
                tenant_id=getattr(tenant, 'id', None) or crop_input.crop.tenant_id,
                content_type=ContentType.objects.get_for_model(Supply),
                object_id=supply.id,
                crop=crop_input.crop,
                movement_type='salida',
                quantity=qty,
                unit_value=supply.unit_value,
                origin_location=supply.warehouse.name if supply.warehouse_id else None,
                notes=(
                    f"Aplicación en cultivo: {crop_input.crop.name} - "
                    f"{crop_input.input_type}"
                ),
                user=getattr(self.request.user, 'username', '') or '',
            )

class CropEventViewSet(viewsets.ModelViewSet):
    queryset = CropEvent.objects.all()
    serializer_class = CropEventSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]


# =============================================================================
# VIEWSETS PARA CATALOGO DE CULTIVOS Y CICLOS DE CULTIVO
# =============================================================================

class CropCatalogViewSet(viewsets.ReadOnlyModelViewSet):
    """
    ViewSet de solo lectura para el catálogo de cultivos.
    El catálogo es gestionado por admin/management commands, no por usuarios.
    
    GET /api/crop/catalog/        -> Lista de cultivos (ligero)
    GET /api/crop/catalog/<id>/   -> Detalle con etapas fenológicas
    GET /api/crop/catalog/<id>/stages/ -> Solo etapas del cultivo
    """
    queryset = CropCatalog.objects.filter(is_active=True)
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get_serializer_class(self):
        if self.action == 'list':
            return CropCatalogListSerializer
        return CropCatalogSerializer

    @action(detail=True, methods=['get'])
    def stages(self, request, pk=None):
        """Retorna las etapas fenológicas de un cultivo del catálogo."""
        catalog = self.get_object()
        stages = catalog.stages.all().order_by('order')
        serializer = PhenologicalStageSerializer(stages, many=True)
        return Response(serializer.data)


class CropCycleViewSet(viewsets.ModelViewSet):
    """
    CRUD completo para ciclos de cultivo por parcela.
    Aislado por tenant automáticamente (django-tenants).
    
    GET    /api/crop/cycles/                    -> Lista ciclos
    POST   /api/crop/cycles/                    -> Crear ciclo
    GET    /api/crop/cycles/<id>/               -> Detalle ciclo
    PUT    /api/crop/cycles/<id>/               -> Actualizar ciclo
    DELETE /api/crop/cycles/<id>/               -> Eliminar ciclo
    GET    /api/crop/cycles/by-parcel/?parcel_id=<id> -> Ciclos de una parcela
    POST   /api/crop/cycles/<id>/interpret/     -> Interpretar índice satelital
    """
    serializer_class = CropCycleSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get_queryset(self):
        queryset = CropCycle.objects.select_related(
            'parcel', 'crop_catalog'
        ).all()
        
        # Filtrar por parcela si se pasa como query param
        parcel_id = self.request.query_params.get('parcel_id')
        if parcel_id:
            queryset = queryset.filter(parcel_id=parcel_id)
        
        # Filtrar por estado
        status_filter = self.request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        
        return queryset

    @action(detail=False, methods=['get'], url_path='by-parcel')
    def by_parcel(self, request):
        """
        Retorna ciclos de cultivo de una parcela específica.
        Query param: parcel_id (requerido)
        """
        parcel_id = request.query_params.get('parcel_id')
        if not parcel_id:
            return Response(
                {'error': 'Se requiere el parámetro parcel_id'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        cycles = self.get_queryset().filter(parcel_id=parcel_id)
        serializer = self.get_serializer(cycles, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='active')
    def active_cycles(self, request):
        """
        Retorna solo los ciclos activos. Opcionalmente filtra por parcel_id.
        """
        cycles = self.get_queryset().filter(status='active')
        parcel_id = request.query_params.get('parcel_id')
        if parcel_id:
            cycles = cycles.filter(parcel_id=parcel_id)
        serializer = self.get_serializer(cycles, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def interpret(self, request, pk=None):
        """
        Interpreta un valor de índice satelital según la etapa fenológica actual.
        
        POST body: { "index_type": "ndvi"|"ndmi"|"savi", "value": 0.65 }
        """
        cycle = self.get_object()
        
        input_serializer = IndexInterpretationSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        
        index_type = input_serializer.validated_data['index_type']
        value = input_serializer.validated_data['value']
        
        interpretation = cycle.get_index_interpretation(index_type, value)
        return Response(interpretation)


# =============================================================================
# VIEWSET PARA PREPARACIÓN DE DATOS ML (SOLO LECTURA)
# =============================================================================

from rest_framework.views import APIView
from .ml_preparation import export_alert_training_dataset, export_cycle_yield_dataset, get_dataset_stats

from .labor_suggestions import build_crop_labor_suggestions
from .models import Crop


class LaborSuggestionsView(APIView):
    """
    GET /api/crop/labor-suggestions/?crop_id=<id>
    Retorna sugerencias de labores según la etapa fenológica del cultivo.
    """
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get(self, request):
        crop_id = request.query_params.get('crop_id')
        if not crop_id:
            return Response({'error': 'crop_id es requerido'}, status=400)
        crop = get_object_or_404(Crop, id=crop_id)
        result = build_crop_labor_suggestions(crop)
        return Response(result)


class MLDatasetStatsView(APIView):
    """
    GET /api/crop/ml/stats/
    Retorna estadísticas de los datasets disponibles para entrenar modelos ML.
    Indica si hay suficientes datos para clasificador y regresión.
    """
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get(self, request):
        tenant_id = getattr(request, 'tenant', None)
        tid = tenant_id.id if tenant_id and tenant_id.schema_name != 'public' else None
        stats = get_dataset_stats(tenant_id=tid)
        return Response(stats)


class MLAlertDatasetView(APIView):
    """
    GET /api/crop/ml/alert-dataset/?format=json|jsonl|csv
    Exporta el dataset etiquetado de alertas agronómicas (features + label de feedback).
    Listo para entrenar un clasificador de falsos positivos.
    """
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get(self, request):
        tenant_id = getattr(request, 'tenant', None)
        tid = tenant_id.id if tenant_id and tenant_id.schema_name != 'public' else None
        fmt = request.query_params.get('format', 'json')
        data = export_alert_training_dataset(tenant_id=tid, output_format='csv' if fmt == 'csv' else 'json')
        if fmt == 'csv' or fmt == 'jsonl':
            return Response(data, content_type='text/plain; charset=utf-8')
        return Response(data)


class MLCycleDatasetView(APIView):
    """
    GET /api/crop/ml/cycle-dataset/?format=json|csv
    Exporta el dataset de ciclos de cultivo con índices satelitales y rendimiento.
    Listo para entrenar un modelo de regresión de rendimiento (ton/ha).
    """
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get(self, request):
        tenant_id = getattr(request, 'tenant', None)
        tid = tenant_id.id if tenant_id and tenant_id.schema_name != 'public' else None
        fmt = request.query_params.get('format', 'json')
        data = export_cycle_yield_dataset(tenant_id=tid, output_format='csv' if fmt == 'csv' else 'json')
        if fmt == 'csv':
            return Response(data, content_type='text/plain; charset=utf-8')
        return Response(data)
