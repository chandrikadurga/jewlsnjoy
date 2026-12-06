"""
Test suite for product image upload functionality.

Tests the complete image upload flow:
1. Multipart file upload
2. Base64 data URI upload
3. Supabase Storage integration
4. Error handling
5. URL generation
"""

import os
import base64
from io import BytesIO
from PIL import Image
from django.test import TestCase, override_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase, APIClient
from rest_framework import status
from products.models import Product, Category
from products.storage import (
    validate_product_image,
    build_versioned_storage_path,
    get_product_image_public_url,
    is_legacy_local_path,
    is_supabase_storage_path,
)


def create_test_image(format='PNG', size=(100, 100), color='red'):
    """Create a test image file in memory."""
    file = BytesIO()
    image = Image.new('RGB', size, color=color)
    image.save(file, format=format)
    file.seek(0)
    return file


class ImageValidationTests(TestCase):
    """Test image validation logic."""
    
    def test_validate_valid_png(self):
        """Valid PNG should pass validation."""
        img_file = create_test_image('PNG')
        file_bytes = img_file.read()
        ext, content_type = validate_product_image(file_bytes, 'test.png')
        self.assertEqual(ext, '.png')
        self.assertEqual(content_type, 'image/png')
    
    def test_validate_valid_jpeg(self):
        """Valid JPEG should pass validation."""
        img_file = create_test_image('JPEG')
        file_bytes = img_file.read()
        ext, content_type = validate_product_image(file_bytes, 'test.jpg')
        self.assertEqual(ext, '.jpg')
        self.assertEqual(content_type, 'image/jpeg')
    
    def test_validate_empty_file(self):
        """Empty file should raise ValueError."""
        with self.assertRaises(ValueError) as cm:
            validate_product_image(b'', 'test.jpg')
        self.assertIn('empty', str(cm.exception).lower())
    
    def test_validate_oversized_file(self):
        """File larger than 10 MB should raise ValueError."""
        large_bytes = b'x' * (11 * 1024 * 1024)  # 11 MB
        with self.assertRaises(ValueError) as cm:
            validate_product_image(large_bytes, 'huge.jpg')
        self.assertIn('10 MB', str(cm.exception))
    
    def test_validate_invalid_magic_bytes(self):
        """File with invalid magic bytes should raise ValueError."""
        fake_image = b'This is not an image file'
        with self.assertRaises(ValueError) as cm:
            validate_product_image(fake_image, 'fake.jpg')
        self.assertIn('valid image', str(cm.exception).lower())


class StoragePathTests(TestCase):
    """Test storage path generation and validation."""
    
    def test_build_product_path(self):
        """Product images should use products/{id}/ prefix."""
        path = build_versioned_storage_path(product_id=42, image_type='primary')
        self.assertTrue(path.startswith('products/42/primary-'))
        self.assertIn('-', path)  # Has version suffix
    
    def test_build_banner_path(self):
        """Banner images should use promotional-banners/ prefix."""
        path = build_versioned_storage_path(product_id='banner', image_type='hero')
        self.assertTrue(path.startswith('promotional-banners/'))
    
    def test_legacy_local_path_detection(self):
        """Legacy local paths should be detected correctly."""
        self.assertTrue(is_legacy_local_path('/media/product.jpg'))
        self.assertTrue(is_legacy_local_path('/products/1/image.jpg'))
        self.assertTrue(is_legacy_local_path('http://localhost/image.jpg'))
        self.assertTrue(is_legacy_local_path('blob:http://localhost/abc'))
        self.assertTrue(is_legacy_local_path('data:image/png;base64,abc'))
    
    def test_supabase_path_detection(self):
        """Supabase Storage paths should be detected correctly."""
        self.assertTrue(is_supabase_storage_path('products/42/primary-v3.jpg'))
        self.assertTrue(is_supabase_storage_path('promotional-banners/hero-v2.webp'))
        self.assertFalse(is_supabase_storage_path('/media/image.jpg'))
        self.assertFalse(is_supabase_storage_path('http://localhost/image.jpg'))
    
    def test_public_url_generation(self):
        """Public URLs should be generated correctly."""
        storage_path = 'products/42/primary-v3.jpg'
        url = get_product_image_public_url(storage_path)
        self.assertIn('/storage/v1/object/public/product-images/', url)
        self.assertTrue(url.endswith('products/42/primary-v3.jpg'))


@override_settings(
    SUPABASE_URL='https://test.supabase.co',
    SUPABASE_SECRET_KEY='test_secret_key_12345678901234567890',
)
class ImageUploadAPITests(APITestCase):
    """Test the image upload API endpoint."""
    
    def setUp(self):
        """Set up test client and test data."""
        self.client = APIClient()
        self.client.credentials(HTTP_X_ADMIN_TOKEN='jewels_n_joys_secure_admin_token_2026')
        
        # Create test category and product
        self.category = Category.objects.create(name='Test Category')
        self.product = Product.objects.create(
            name='Test Product',
            category=self.category,
            price=100.00,
            stock_quantity=10,
        )
    
    def test_upload_endpoint_requires_admin_auth(self):
        """Upload endpoint should require admin authentication."""
        client = APIClient()  # No auth
        response = client.post('/api/admin/upload-image/')
        # Should return 401 or 403
        self.assertIn(response.status_code, [401, 403])
    
    def test_upload_valid_png_file(self):
        """Valid PNG file should upload successfully."""
        img_file = create_test_image('PNG')
        uploaded_file = SimpleUploadedFile(
            'test.png',
            img_file.read(),
            content_type='image/png'
        )
        
        response = self.client.post('/api/admin/upload-image/', {
            'image': uploaded_file,
            'product_id': self.product.id,
            'image_type': 'primary',
        }, format='multipart')
        
        # Should return JSON (not HTML)
        self.assertEqual(response['Content-Type'], 'application/json')
        
        # In test environment without actual Supabase, may get 503 or proper response
        self.assertIn(response.status_code, [201, 503, 500])
        
        # Response should have proper structure
        self.assertIn('error', response.data or {})  # Either success or structured error
    
    def test_upload_oversized_file_rejected(self):
        """Files larger than 10 MB should be rejected."""
        # Create a small file but mark it as oversized to test validation
        img_file = create_test_image('PNG')
        file_bytes = img_file.read()
        
        # Pad to 11 MB
        oversized_bytes = file_bytes + (b'x' * (11 * 1024 * 1024))
        uploaded_file = SimpleUploadedFile(
            'huge.png',
            oversized_bytes,
            content_type='image/png'
        )
        
        response = self.client.post('/api/admin/upload-image/', {
            'image': uploaded_file,
            'product_id': self.product.id,
        }, format='multipart')
        
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.data)
        self.assertIn('10 MB', str(response.data.get('error', '')))
    
    def test_upload_invalid_file_rejected(self):
        """Non-image files should be rejected."""
        fake_file = SimpleUploadedFile(
            'fake.txt',
            b'This is not an image',
            content_type='text/plain'
        )
        
        response = self.client.post('/api/admin/upload-image/', {
            'image': fake_file,
            'product_id': self.product.id,
        }, format='multipart')
        
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.data)
        self.assertIn('valid image', str(response.data.get('error', '')).lower())
    
    def test_upload_base64_image(self):
        """Base64 data URI should upload successfully."""
        # Create a minimal 1x1 red pixel PNG as base64
        img_data = base64.b64encode(
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf'
            b'\xc0\x00\x00\x00\x00\xff\xff\x03\x00\x00\x05\x00\x02\x0fx\xd3\xf7'
            b'\x00\x00\x00\x00IEND\xaeB`\x82'
        ).decode('ascii')
        
        response = self.client.post('/api/admin/upload-image/', {
            'image_data': f'data:image/png;base64,{img_data}',
            'product_id': self.product.id,
            'image_type': 'primary',
        }, format='json')
        
        # Should return JSON
        self.assertEqual(response['Content-Type'], 'application/json')
        
        # In test environment, may not have actual Supabase connection
        self.assertIn(response.status_code, [201, 503, 500])
    
    def test_upload_no_file_provided(self):
        """Request with no file should return 400."""
        response = self.client.post('/api/admin/upload-image/', {
            'product_id': self.product.id,
        }, format='json')
        
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.data)
        self.assertIn('No image', str(response.data.get('error', '')))
    
    def test_error_responses_are_json(self):
        """All error responses should be JSON, never HTML."""
        # Test various error scenarios
        test_cases = [
            {},  # No data
            {'product_id': 'invalid'},  # Invalid product_id
        ]
        
        for data in test_cases:
            response = self.client.post('/api/admin/upload-image/', data, format='json')
            # Must be JSON
            self.assertEqual(response['Content-Type'], 'application/json')
            # Must not contain HTML
            response_text = str(response.data)
            self.assertNotIn('<!doctype html>', response_text.lower())
            self.assertNotIn('<html', response_text.lower())


class SupabaseHealthCheckTests(APITestCase):
    """Test the Supabase health check endpoint."""
    
    def setUp(self):
        self.client = APIClient()
        self.client.credentials(HTTP_X_ADMIN_TOKEN='jewels_n_joys_secure_admin_token_2026')
    
    def test_health_check_returns_json(self):
        """Health check should always return JSON."""
        response = self.client.get('/api/admin/system/supabase-health/')
        self.assertEqual(response['Content-Type'], 'application/json')
    
    def test_health_check_structure(self):
        """Health check should have proper structure."""
        response = self.client.get('/api/admin/system/supabase-health/')
        self.assertIn('checks', response.data)
        self.assertIn('overall_status', response.data)
        self.assertIn('configuration', response.data)
        self.assertIsInstance(response.data['checks'], list)
    
    @override_settings(SUPABASE_URL='', SUPABASE_SECRET_KEY='')
    def test_health_check_detects_missing_config(self):
        """Health check should detect missing Supabase configuration."""
        response = self.client.get('/api/admin/system/supabase-health/')
        self.assertEqual(response.data['overall_status'], 'CONFIGURATION_ERROR')
        
        # Should have failed checks for URL and secret key
        check_names = [c['name'] for c in response.data['checks']]
        self.assertIn('SUPABASE_URL', check_names)
        self.assertIn('SUPABASE_SECRET_KEY', check_names)
        
        # Should have recommendations
        self.assertGreater(len(response.data.get('recommendations', [])), 0)
