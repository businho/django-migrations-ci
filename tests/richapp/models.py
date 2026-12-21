"""An app with many kinds of columns, constraints, indexes and values.

The equivalence tests use it to compare a database restored from the cache
with a database created by its migrations.
"""

from django.db import models
from django.db.models.functions import Lower


class Depot(models.Model):
    name = models.CharField(max_length=50, unique=True, db_comment="Shown to drivers")
    slug = models.SlugField(max_length=20)
    opened_on = models.DateField()
    capacity = models.PositiveSmallIntegerField(db_default=10)

    class Meta:
        # This name sorts after the tables that reference it: a dump in name
        # order creates and fills them before this one.
        db_table = "richapp_zz_depot"
        db_table_comment = "Where the buses spend the night"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(capacity__gte=1),
                name="richapp_depot_capacity_gte_1",
            ),
        ]


class Vehicle(models.Model):
    depot = models.ForeignKey(Depot, on_delete=models.PROTECT)
    replaces = models.ForeignKey("self", null=True, on_delete=models.SET_NULL)
    uid = models.UUIDField(unique=True)
    plate = models.CharField(max_length=10)
    seats = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=14, decimal_places=2)
    odometer = models.BigIntegerField()
    consumption = models.FloatField()
    is_active = models.BooleanField(default=True)
    remarks = models.TextField()
    specs = models.JSONField()
    photo = models.BinaryField(null=True)
    bought_at = models.DateTimeField()
    first_departure = models.TimeField(null=True)
    warranty = models.DurationField(null=True)
    color = models.CharField(max_length=20, default="white")

    class Meta:
        indexes = [
            models.Index(
                fields=["depot", "-seats"],
                name="richapp_vehicle_depot_seats",
            ),
            models.Index(Lower("plate"), name="richapp_vehicle_plate_lower"),
            models.Index(
                fields=["plate"],
                condition=models.Q(is_active=True),
                name="richapp_vehicle_active_plate",
            ),
            models.Index(fields=["bought_at"], name="richapp_vehicle_bought_at"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["depot", "plate"],
                name="richapp_vehicle_depot_plate",
            ),
            models.CheckConstraint(
                condition=models.Q(seats__gt=0),
                name="richapp_vehicle_seats_gt_0",
            ),
            models.CheckConstraint(
                condition=models.Q(odometer__lte=2**63 - 1),
                name="richapp_vehicle_odometer_max",
            ),
        ]


class Route(models.Model):
    code = models.CharField(max_length=10, primary_key=True)
    vehicles = models.ManyToManyField(Vehicle)
