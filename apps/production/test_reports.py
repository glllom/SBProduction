from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from apps.engineering.models import ProductionStation
from apps.orders.models import Order, OrderStatus

User = get_user_model()


class MasterReportTemplateTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testmaster', password='password123')
        self.client.login(username='testmaster', password='password123')
        self.order = Order.objects.create(
            order_number='ORD-TEST-PRINT-001',
            customer='Israel Israeli',
            status=OrderStatus.NEW,
        )

    def test_base_report_template_elements(self):
        """Проверка наличия базового шаблона с кнопками Печать, Закрыть и автопечатью"""
        content = render_to_string('production/reports/base_report.html', {
            'order': self.order,
        })
        self.assertIn('window.print()', content)
        self.assertIn('window.close()', content)
        self.assertIn('no-print', content)
        self.assertIn('autoprint', content)

    def test_master_report_template_rendering(self):
        """Проверка рендеринга мастер-отчёта с несколькими секциями"""
        sections = [
            {
                'station_code': 'FRAMES',
                'report_label': 'משקופים',
                'include_template': 'production/includes/report_alum_frames.html',
                'order_spec': None,
                'groups_data': [],
                'enriched_frames_items': [],
                'enriched_doors_items': [],
                'is_portrait': False,
            },
            {
                'station_code': 'DOORS',
                'report_label': 'דלתות',
                'include_template': 'production/includes/report_alum_doors.html',
                'order_spec': None,
                'groups_data': [],
                'enriched_frames_items': [],
                'enriched_doors_items': [],
                'is_portrait': False,
            },
        ]
        content = render_to_string('production/reports/master_report.html', {
            'order': self.order,
            'sections': sections,
            'stage_label': 'שלב א',
        })
        self.assertIn('window.print()', content)
        self.assertIn('window.close()', content)
        self.assertIn("מאסטר דו''ח ייצור", content)

    def test_standalone_reports_extend_base(self):
        """Проверка автономных шаблонов отчётов (не идущих через master_report.html)"""
        standalone_templates = [
            'production/reports/report_warehouse_hardware.html',
            'production/reports/split_measurer_report.html',
            'production/reports/order_sketches_report.html',
        ]
        for tmpl in standalone_templates:
            content = render_to_string(tmpl, {
                'order': self.order,
                'batches_label': 'הכל',
            })
            self.assertIn('window.print()', content, f"Template {tmpl} missing print button")
            self.assertIn('window.close()', content, f"Template {tmpl} missing close/cancel button")

    def test_single_section_master_report_orientations(self):
        """Проверка портретной и альбомной ориентации для одиночных отчётов через master_report.html"""
        cases = [
            ('production/includes/report_press.html', 'פרס', True, 'portrait'),
            ('production/includes/report_wood_frames.html', 'משקופי עץ', True, 'portrait'),
            ('production/includes/report_alum_doors.html', 'דלתות אלומיניום', False, 'landscape'),
            ('production/includes/report_alum_frames.html', 'משקופי אלומיניום', False, 'landscape'),
            ('production/includes/report_cut_sheets.html', 'חיתוך לוחות', False, 'landscape'),
            ('production/includes/report_facing.html', 'חזיתות', False, 'landscape'),
        ]
        for include_tmpl, label, is_portrait, expected_cls in cases:
            content = render_to_string('production/reports/master_report.html', {
                'order': self.order,
                'sections': [{
                    'station_code': 'TEST',
                    'report_label': label,
                    'include_template': include_tmpl,
                    'order_spec': None,
                    'groups_data': [],
                    'enriched_frames_items': [],
                    'enriched_doors_items': [],
                    'panel_groups': [],
                    'frame_groups': [],
                    'facings_data': [],
                    'is_portrait': is_portrait,
                }],
                'batches_label': 'הכל',
            })
            self.assertIn(f'page mb-4 {expected_cls}', content, f"{include_tmpl} missing {expected_cls} class")
            self.assertIn(f'{label} - הזמנה {self.order.order_number}', content)
            self.assertIn('window.print()', content)

    def test_master_report_mixed_orientations(self):
        """Проверка смешанной ориентации (портретной и альбомной) в мастер-отчёте"""
        sections = [
            {
                'station_code': 'PRESS',
                'report_label': 'פרס',
                'include_template': 'production/includes/report_press.html',
                'order_spec': None,
                'groups_data': [],
                'panel_groups': [],
                'is_portrait': True,
            },
            {
                'station_code': 'DOORS',
                'report_label': 'דלתות אלומיניום',
                'include_template': 'production/includes/report_alum_doors.html',
                'order_spec': None,
                'groups_data': [],
                'enriched_doors_items': [],
                'is_portrait': False,
            },
        ]
        content = render_to_string('production/reports/master_report.html', {
            'order': self.order,
            'sections': sections,
            'stage_label': 'שלב א',
        })
        self.assertIn('page mb-4 portrait', content)
        self.assertIn('page mb-4 landscape', content)

    def test_split_measurer_report_standalone(self):
        """Проверка, что отчёт замерщика изолирован и содержит заголовок"""
        content = render_to_string('production/reports/split_measurer_report.html', {
            'order': self.order,
        })
        self.assertIn('window.print()', content)
        self.assertIn('window.close()', content)
        self.assertIn('דו"ח למדידה', content)

    @patch('apps.production.services.OrderValidationService.validate_for_report')
    @patch('apps.production.services.TechnicalSpecService.get_or_build_spec')
    def test_station_report_master_portrait_detection_and_warehouse_exclusion(self, mock_get_spec, mock_validate):
        """Проверка ориентации секций в station_report(?station=ALL) и исключения WAREHOUSE"""
        from apps.production.services import ValidationResult
        mock_validate.return_value = ValidationResult(is_valid=True, errors=[])
        mock_get_spec.return_value = (None, False)

        stations_cfg = [
            ('PRESS', 'פרס', 'production/includes/report_press.html'),
            ('FRAMES', 'משקופים', 'production/includes/report_wood_frames.html'),
            ('alum_doors', 'דלתות', 'production/includes/report_alum_doors.html'),
            ('WAREHOUSE', 'מחסן', 'production/reports/report_warehouse_hardware.html'),
        ]
        for code, title, tmpl in stations_cfg:
            ProductionStation.objects.update_or_create(
                code=code,
                defaults={
                    'name': title,
                    'label': title,
                    'template_name': tmpl,
                    'active': True,
                    'specification_type': ProductionStation.SpecType.REPORT,
                },
            )

        response = self.client.get(reverse('production:station-report', kwargs={'pk': self.order.id}) + '?station=ALL')
        self.assertEqual(response.status_code, 200)
        sections = response.context['sections']
        sec_map = {s['station_code']: s for s in sections}

        self.assertNotIn('WAREHOUSE', sec_map)
        self.assertIn('PRESS', sec_map)
        self.assertTrue(sec_map['PRESS']['is_portrait'])
        self.assertEqual(sec_map['PRESS']['include_template'], 'production/includes/report_press.html')

        self.assertIn('FRAMES', sec_map)
        self.assertTrue(sec_map['FRAMES']['is_portrait'])
        self.assertEqual(sec_map['FRAMES']['include_template'], 'production/includes/report_wood_frames.html')

        self.assertIn('alum_doors', sec_map)
        self.assertFalse(sec_map['alum_doors']['is_portrait'])
        self.assertEqual(sec_map['alum_doors']['include_template'], 'production/includes/report_alum_doors.html')

    @patch('apps.production.views.StationTrackingService.get_station_batch_summary')
    def test_print_all_filters_by_station(self, mock_summary):
        """Проверка, что параметр ?station= печатает только указанный участок"""
        ProductionStation.objects.create(name='תחנה א', code='ST_A', active=True, order=1)
        ProductionStation.objects.create(name='תחנה ב', code='ST_B', active=True, order=2)
        mock_summary.return_value = [
            {'display_order_batch': 'ORD-1', 'customer': 'Client', 'doors_count': 2, 'completion_date': None}
        ]

        response = self.client.get(reverse('production:tracking_print_all') + '?station=st_b')
        self.assertEqual(response.status_code, 200)
        sheets = response.context['sheets']
        self.assertEqual([s['station'].code for s in sheets], ['ST_B'])
        self.assertEqual(sheets[0]['total_doors'], 2)
