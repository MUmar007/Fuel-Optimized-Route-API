from django.db import models


class FuelStation(models.Model):
    GEOCODE_EXACT = 'exact'
    GEOCODE_CITY_FALLBACK = 'city_fallback'
    GEOCODE_FAILED = 'failed'
    GEOCODE_PENDING = 'pending'
    GEOCODE_STATUS_CHOICES = [
        (GEOCODE_EXACT, 'Exact'),
        (GEOCODE_CITY_FALLBACK, 'City Fallback'),
        (GEOCODE_FAILED, 'Failed'),
        (GEOCODE_PENDING, 'Pending'),
    ]

    truckstop_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    price = models.DecimalField(max_digits=8, decimal_places=5)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    geocode_status = models.CharField(
        max_length=20,
        choices=GEOCODE_STATUS_CHOICES,
        default=GEOCODE_PENDING,
        db_index=True,
    )

    class Meta:
        indexes = [
            models.Index(fields=['latitude', 'longitude']),
        ]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
