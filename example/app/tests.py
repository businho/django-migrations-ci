from django.test import TestCase

from app.models import Example


class TestExample(TestCase):
    def test_table_of_the_migrations(self):
        # It fails in a database without the tables of the migrations.
        self.assertEqual(Example.objects.count(), 0)
