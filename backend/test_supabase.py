"""
Test Supabase Storage connectivity and product-images bucket health.
"""
import os
import sys
import requests
from dotenv import load_dotenv

# Load environment
load_dotenv()

SUPABASE_URL = os.getenv('SUPABASE_URL', '').rstrip('/')
SUPABASE_SECRET = os.getenv('SUPABASE_SECRET_KEY', '')
PRODUCT_IMAGES_BUCKET = 'product-images'

def main():
    print("=" * 60)
    print("SUPABASE STORAGE DIAGNOSTIC")
    print("=" * 60)
    
    # Check configuration
    print(f"\n✓ SUPABASE_URL: {SUPABASE_URL}")
    print(f"✓ SUPABASE_SECRET_KEY: {'*' * min(len(SUPABASE_SECRET), 20)}... ({len(SUPABASE_SECRET)} chars)")
    
    if not SUPABASE_URL or not SUPABASE_SECRET:
        print("\n❌ ERROR: Supabase credentials are not configured")
        sys.exit(1)
    
    headers = {
        'Authorization': f'Bearer {SUPABASE_SECRET}',
        'apiKey': SUPABASE_SECRET,
    }
    
    # Test 1: Check if bucket exists
    print(f"\n[TEST 1] Checking if '{PRODUCT_IMAGES_BUCKET}' bucket exists...")
    try:
        bucket_url = f"{SUPABASE_URL}/storage/v1/bucket/{PRODUCT_IMAGES_BUCKET}"
        response = requests.get(bucket_url, headers=headers, timeout=10)
        
        if response.status_code == 200:
            print(f"✓ Bucket '{PRODUCT_IMAGES_BUCKET}' EXISTS")
            print(f"  Response: {response.json()}")
        elif response.status_code == 404:
            print(f"❌ Bucket '{PRODUCT_IMAGES_BUCKET}' DOES NOT EXIST")
            print(f"  Creating bucket...")
            
            # Try to create the bucket
            create_url = f"{SUPABASE_URL}/storage/v1/bucket"
            create_payload = {
                'id': PRODUCT_IMAGES_BUCKET,
                'name': PRODUCT_IMAGES_BUCKET,
                'public': True,
                'fileSizeLimit': 10485760,  # 10 MB
                'allowedMimeTypes': ['image/jpeg', 'image/png', 'image/webp', 'image/gif', 'image/avif'],
            }
            create_response = requests.post(
                create_url,
                headers={**headers, 'Content-Type': 'application/json'},
                json=create_payload,
                timeout=10
            )
            
            if create_response.status_code in (200, 201):
                print(f"✓ Successfully CREATED bucket '{PRODUCT_IMAGES_BUCKET}'")
            else:
                print(f"❌ Failed to create bucket: {create_response.status_code}")
                print(f"  Response: {create_response.text}")
        else:
            print(f"❌ Unexpected response: {response.status_code}")
            print(f"  Response: {response.text}")
    except Exception as e:
        print(f"❌ ERROR: {str(e)}")
        sys.exit(1)
    
    # Test 2: Try to list files in bucket
    print(f"\n[TEST 2] Listing files in '{PRODUCT_IMAGES_BUCKET}' bucket...")
    try:
        list_url = f"{SUPABASE_URL}/storage/v1/object/list/{PRODUCT_IMAGES_BUCKET}"
        list_payload = {
            'limit': 10,
            'offset': 0,
            'sortBy': {'column': 'created_at', 'order': 'desc'},
        }
        response = requests.post(
            list_url,
            headers={**headers, 'Content-Type': 'application/json'},
            json=list_payload,
            timeout=10
        )
        
        if response.status_code == 200:
            files = response.json()
            print(f"✓ Found {len(files)} file(s) in bucket")
            if files:
                print(f"  Recent files:")
                for f in files[:5]:
                    print(f"    - {f.get('name', 'unknown')}")
        else:
            print(f"⚠️  Could not list files: {response.status_code}")
            print(f"  Response: {response.text}")
    except Exception as e:
        print(f"⚠️  List operation error: {str(e)}")
    
    # Test 3: Try to upload a test image
    print(f"\n[TEST 3] Testing image upload...")
    try:
        # Create a minimal 1x1 PNG image
        import base64
        # 1x1 red pixel PNG
        test_png = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=='
        )
        
        test_path = 'products/test/diagnostic-test.png'
        upload_url = f"{SUPABASE_URL}/storage/v1/object/{PRODUCT_IMAGES_BUCKET}/{test_path}"
        
        response = requests.post(
            upload_url,
            headers={
                **headers,
                'Content-Type': 'image/png',
                'x-upsert': 'true',
            },
            data=test_png,
            timeout=20
        )
        
        if response.status_code in (200, 201):
            print(f"✓ Successfully UPLOADED test image")
            public_url = f"{SUPABASE_URL}/storage/v1/object/public/{PRODUCT_IMAGES_BUCKET}/{test_path}"
            print(f"  Public URL: {public_url}")
            
            # Verify the uploaded image is accessible
            verify_response = requests.head(public_url, timeout=10)
            if verify_response.status_code == 200:
                print(f"✓ Test image is PUBLICLY ACCESSIBLE")
            else:
                print(f"⚠️  Test image uploaded but not accessible: {verify_response.status_code}")
        else:
            print(f"❌ Upload FAILED: {response.status_code}")
            print(f"  Response: {response.text}")
    except Exception as e:
        print(f"❌ Upload test error: {str(e)}")
    
    print("\n" + "=" * 60)
    print("DIAGNOSTIC COMPLETE")
    print("=" * 60)

if __name__ == '__main__':
    main()
