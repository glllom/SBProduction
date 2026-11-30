import csv

from django.core.management.base import BaseCommand

from apps.production.models import DoorLabel

FIELDS = [
    'id', 'order_number', 'client_name', 'completion_date',
    'item_mark', 'total_items', 'leaf_role', 'label_type',
    'product_family_name', 'product_family_code',
    'width', 'width_bottom', 'height', 'direction', 'edge_type', 'is_paint',
    'lock_name', 'lock_height',
    'hinge_name', 'hinge_1', 'hinge_2', 'hinge_3', 'hinge_4', 'hinge_5',
    'addons_summary', 'comment',
    'target_machine', 'qr_payload', 'front_program_code',
]


class Command(BaseCommand):
    help = 'Выгружает DoorLabel в CSV для вёрстки шаблонов BarTender'

    def add_arguments(self, parser):
        parser.add_argument(
            '--out',
            default=r'C:\Users\glebo\PycharmProjects\SBProduction\door_labels.csv',
            help='Путь к CSV-файлу',
        )
        parser.add_argument(
            '--order',
            default=None,
            help='Выгрузить только конкретный номер заказа',
        )

    def handle(self, *args, **options):
        qs = DoorLabel.objects.all().order_by(
            'order_number', 'item_mark', 'leaf_role', 'label_type'
        )
        if options['order']:
            qs = qs.filter(order_number=options['order'])

        rows = list(qs.values(*FIELDS))
        with open(options['out'], 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)

        self.stdout.write(
            self.style.SUCCESS(f"Выгружено {len(rows)} наклеек -> {options['out']}")
        )
