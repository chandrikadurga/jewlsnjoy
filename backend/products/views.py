"""
Django REST API views for Jewels N' Joys.
Full-stack database queries for public storefront and admin dashboard.
"""

import os
import json
import logging
import uuid
import urllib.request
from decimal import Decimal
from pathlib import Path
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core.signing import TimestampSigner, BadSignature, SignatureExpired
from django.db.models import Sum, Q, Count
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.renderers import JSONRenderer

admin_signer = TimestampSigner(salt='jewlsnjoy-admin-auth')

logger = logging.getLogger(__name__)

from .models import Category, Product, ProductImage, Order, OrderItem, Review, StorePolicy, StoreCustomization
from .serializers import (
    CategorySerializer,
    ProductSerializer,
    ProductListSerializer,
    AdminProductWriteSerializer,
    OrderSerializer,
    OrderCreateSerializer,
    ReviewSerializer,
    StorePolicySerializer,
)


# ─── Public Storefront Views ──────────────────────────────────────────────────

class ProductListView(APIView):
    """
    GET /api/products/
    Returns all products from the database with category, style, featured, bestseller, and search filtering.
    """
    def get(self, request):
        queryset = Product.objects.select_related('category').prefetch_related('images').all()

        # Category filter
        category = request.query_params.get('category')
        if category:
            queryset = queryset.filter(
                Q(category__slug__iexact=category) | Q(category__name__iexact=category)
            )

        # Style filter
        style = request.query_params.get('style')
        if style:
            # JSONField style contains
            queryset = queryset.filter(style_tags__icontains=style)

        # Featured filter
        featured = request.query_params.get('featured')
        if featured == 'true':
            queryset = queryset.filter(is_featured=True)

        # Bestseller filter
        bestseller = request.query_params.get('bestseller')
        if bestseller == 'true':
            queryset = queryset.filter(is_bestseller=True)

        # Search filter
        search = request.query_params.get('search')
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search) |
                Q(description__icontains=search) |
                Q(category__name__icontains=search)
            )

        # In-stock filter: only applied when explicitly specified via query param
        in_stock_param = request.query_params.get('in_stock')
        if in_stock_param == 'true':
            queryset = queryset.filter(in_stock=True, stock_quantity__gt=0)
        elif in_stock_param == 'false':
            queryset = queryset.filter(Q(in_stock=False) | Q(stock_quantity=0))

        serializer = ProductListSerializer(queryset, many=True)
        response = Response({
            'count': queryset.count(),
            'results': serializer.data
        })
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response


class ProductDetailView(APIView):
    """
    GET /api/products/<id>/
    """
    def get(self, request, pk):
        try:
            product = Product.objects.select_related('category').prefetch_related('images').get(pk=pk)
            response = Response(ProductSerializer(product).data)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            response['Pragma'] = 'no-cache'
            return response
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=status.HTTP_404_NOT_FOUND)


class ProductReviewsView(APIView):
    """
    GET /api/products/<pk>/reviews/
    Returns approved reviews for a product, with verified purchases marked.
    """
    def get(self, request, pk):
        product = get_object_or_404(Product, pk=pk)
        # Only show approved reviews to public
        reviews = product.reviews.filter(is_approved=True).select_related('product', 'order')
        serializer = ReviewSerializer(reviews, many=True, context={'request': request})
        
        # Calculate review statistics
        total_reviews = reviews.count()
        if total_reviews > 0:
            from django.db.models import Avg
            avg_rating = reviews.aggregate(Avg('rating'))['rating__avg']
            verified_count = reviews.filter(is_verified_buyer=True).count()
            rating_distribution = {
                '5': reviews.filter(rating=5).count(),
                '4': reviews.filter(rating=4).count(),
                '3': reviews.filter(rating=3).count(),
                '2': reviews.filter(rating=2).count(),
                '1': reviews.filter(rating=1).count(),
            }
        else:
            avg_rating = 0
            verified_count = 0
            rating_distribution = {'5': 0, '4': 0, '3': 0, '2': 0, '1': 0}
        
        return Response({
            'reviews': serializer.data,
            'statistics': {
                'total': total_reviews,
                'average_rating': round(avg_rating, 1) if avg_rating else 0,
                'verified_count': verified_count,
                'distribution': rating_distribution
            }
        })


class ReviewCreateView(APIView):
    """
    POST /api/reviews/create/
    Creates a review with purchase verification.
    Requires either authenticated user OR order_number + email for guest verification.
    """
    def post(self, request):
        product_id = request.data.get('product')
        rating = request.data.get('rating')
        title = request.data.get('title', '')
        comment = request.data.get('comment', '')
        author_name = request.data.get('author_name', '')
        order_number = request.data.get('order_number', '')
        
        if not product_id:
            return Response({'error': 'Product ID is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        if not rating or not comment:
            return Response({'error': 'Rating and comment are required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            product = Product.objects.get(pk=product_id)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=status.HTTP_404_NOT_FOUND)
        
        # Get authenticated user if available
        auth_user = get_authenticated_supabase_user(request)
        user_id = auth_user['uid'] if auth_user else ''
        user_email = auth_user['email'] if auth_user else request.data.get('email', '')
        
        # Verify purchase eligibility
        verified_order = None
        is_verified = False
        
        if user_id:
            # Authenticated user: find any delivered/shipped order with this product
            verified_order = Order.objects.filter(
                user_id=user_id,
                items__product=product,
                status__in=['delivered', 'shipped', 'out_for_delivery']
            ).first()
            
            # Check for duplicate review
            existing = Review.objects.filter(product=product, user_id=user_id).first()
            if existing:
                return Response({
                    'error': 'You have already reviewed this product',
                    'existing_review_id': existing.id
                }, status=status.HTTP_400_BAD_REQUEST)
                
        elif order_number and user_email:
            # Guest user: verify with order number and email
            verified_order = Order.objects.filter(
                order_number__iexact=order_number,
                customer_email__iexact=user_email,
                items__product=product,
                status__in=['delivered', 'shipped', 'out_for_delivery']
            ).first()
            
            # Check for duplicate review by email
            existing = Review.objects.filter(product=product, author_email__iexact=user_email).first()
            if existing:
                return Response({
                    'error': 'A review from this email already exists for this product',
                    'existing_review_id': existing.id
                }, status=status.HTTP_400_BAD_REQUEST)
        else:
            return Response({
                'error': 'Authentication required or provide order_number and email to verify purchase'
            }, status=status.HTTP_401_UNAUTHORIZED)
        
        if verified_order:
            is_verified = True
        
        # Allow review only if purchase is verified OR if you want to allow unverified reviews
        # For strict policy: require verified purchase
        if not is_verified:
            return Response({
                'error': 'Purchase verification failed. You can only review products you have purchased.',
                'hint': 'Order must be shipped or delivered to leave a review'
            }, status=status.HTTP_403_FORBIDDEN)
        
        # Use customer name from order if not provided
        if not author_name and verified_order:
            author_name = verified_order.customer_name
        
        # Create the review
        review = Review.objects.create(
            product=product,
            order=verified_order,
            user_id=user_id,
            author_name=author_name or 'Anonymous',
            author_email=user_email,
            rating=int(rating),
            title=title,
            comment=comment,
            is_verified_buyer=is_verified,
            is_approved=True  # Auto-approve verified purchases; set False for moderation
        )
        
        serializer = ReviewSerializer(review, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ReviewUpdateView(APIView):
    """
    PUT /api/reviews/<pk>/
    DELETE /api/reviews/<pk>/
    Update or delete own review.
    """
    def put(self, request, pk):
        review = get_object_or_404(Review, pk=pk)
        
        # Verify ownership
        auth_user = get_authenticated_supabase_user(request)
        if not auth_user or auth_user['uid'] != review.user_id:
            return Response({'error': 'Unauthorized'}, status=status.HTTP_403_FORBIDDEN)
        
        # Update fields
        review.rating = int(request.data.get('rating', review.rating))
        review.title = request.data.get('title', review.title)
        review.comment = request.data.get('comment', review.comment)
        review.save()
        
        serializer = ReviewSerializer(review, context={'request': request})
        return Response(serializer.data)
    
    def delete(self, request, pk):
        review = get_object_or_404(Review, pk=pk)
        
        # Verify ownership or admin
        auth_user = get_authenticated_supabase_user(request)
        is_admin = hasattr(request, 'user') and getattr(request.user, 'is_staff', False)
        
        if not is_admin and (not auth_user or auth_user['uid'] != review.user_id):
            return Response({'error': 'Unauthorized'}, status=status.HTTP_403_FORBIDDEN)
        
        review.delete()
        return Response({'message': 'Review deleted successfully'}, status=status.HTTP_204_NO_CONTENT)


class ReviewEligibilityView(APIView):
    """
    GET /api/reviews/eligibility/<int:product_id>/
    Check if authenticated user can review a product.
    """
    def get(self, request, product_id):
        auth_user = get_authenticated_supabase_user(request)
        if not auth_user:
            return Response({
                'eligible': False,
                'reason': 'Authentication required'
            })
        
        try:
            product = Product.objects.get(pk=product_id)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=status.HTTP_404_NOT_FOUND)
        
        user_id = auth_user['uid']
        
        # Check if already reviewed
        existing_review = Review.objects.filter(product=product, user_id=user_id).first()
        if existing_review:
            return Response({
                'eligible': False,
                'reason': 'Already reviewed',
                'existing_review': ReviewSerializer(existing_review, context={'request': request}).data
            })
        
        # Check if purchased and delivered
        purchased_order = Order.objects.filter(
            user_id=user_id,
            items__product=product,
            status__in=['delivered', 'shipped', 'out_for_delivery']
        ).first()
        
        if purchased_order:
            return Response({
                'eligible': True,
                'order_number': purchased_order.order_number,
                'product': {
                    'id': product.id,
                    'name': product.name,
                    'image': product.primary_image_url
                }
            })
        
        return Response({
            'eligible': False,
            'reason': 'No verified purchase found. Order must be shipped or delivered.',
            'hint': 'You can only review products you have purchased.'
        })



class ProductBySlugView(APIView):
    """
    GET /api/products/slug/<slug>/
    """
    def get(self, request, slug):
        try:
            product = Product.objects.select_related('category').prefetch_related('images').get(slug=slug)
            response = Response(ProductSerializer(product).data)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            response['Pragma'] = 'no-cache'
            return response
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=status.HTTP_404_NOT_FOUND)


class FeaturedProductsView(APIView):
    """
    GET /api/products/featured/
    """
    def get(self, request):
        products = Product.objects.filter(is_featured=True).order_by('id')[:8]
        response = Response(ProductListSerializer(products, many=True).data)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response


class BestsellerProductsView(APIView):
    """
    GET /api/products/bestsellers/
    """
    def get(self, request):
        products = Product.objects.filter(is_bestseller=True).order_by('id')[:8]
        response = Response(ProductListSerializer(products, many=True).data)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response


class CategoryListView(APIView):
    """
    GET /api/categories/
    """
    def get(self, request):
        categories = Category.objects.all()
        return Response(CategorySerializer(categories, many=True).data)


def get_authenticated_supabase_user(request):
    """
    Extracts Bearer token from request Authorization header and verifies it with Supabase Auth API.
    Returns:
      {
        'uid': '<uuid>',
        'email': '<email>',
        'email_verified': True/False,
        'user_metadata': {...}
      }
    or None if unauthenticated / invalid.
    """
    auth_header = request.headers.get('Authorization') or request.META.get('HTTP_AUTHORIZATION', '')
    if not auth_header or not auth_header.startswith('Bearer '):
        return None

    token = auth_header.split(' ', 1)[1].strip()
    if not token:
        return None

    supabase_url = getattr(settings, 'SUPABASE_URL', 'https://hlxffdtkghzednkpwxlb.supabase.co').rstrip('/')
    anon_key = getattr(settings, 'SUPABASE_ANON_KEY', '')

    user_endpoint = f"{supabase_url}/auth/v1/user"
    req = urllib.request.Request(
        user_endpoint,
        headers={
            'apikey': anon_key,
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json'
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            if response.status == 200:
                data = json.loads(response.read().decode('utf-8'))
                uid = data.get('id')
                if not uid:
                    return None
                email = (data.get('email') or '').strip().lower()
                email_confirmed_at = data.get('email_confirmed_at')
                email_verified = bool(email_confirmed_at)
                return {
                    'uid': str(uid),
                    'email': email,
                    'email_verified': email_verified,
                    'user_metadata': data.get('user_metadata', {})
                }
    except Exception as e:
        logger.warning("Supabase token verification failed: %s", str(e))
        return None

    return None


class OrderCreateView(APIView):
    """
    POST /api/orders/
    Called by storefront checkout to persist customer order.
    Zero-Trust Security: user_id is never accepted from the request body.
    Server extracts and verifies Supabase JWT if present; otherwise sets empty string for guest.
    """
    def post(self, request):
        auth_user = get_authenticated_supabase_user(request)
        verified_uid = auth_user['uid'] if auth_user else ''

        serializer = OrderCreateSerializer(data=request.data)
        if serializer.is_valid():
            order = serializer.save(user_id=verified_uid)
            return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class CustomerOrderListView(APIView):
    """
    GET /api/orders/my-orders/
    Returns orders belonging to the authenticated customer.
    Requires verified Supabase Bearer token.
    Claims legacy unassigned orders (user_id='') ONLY IF the user's email is verified.
    """
    def get(self, request):
        auth_user = get_authenticated_supabase_user(request)
        if not auth_user or not auth_user.get('uid'):
            return Response({'error': 'Authentication required'}, status=status.HTTP_401_UNAUTHORIZED)

        user_uid = auth_user['uid']
        user_email = auth_user.get('email', '')
        email_verified = auth_user.get('email_verified', False)

        # Legacy order claiming: ONLY claim if customer's email is verified through Supabase
        if email_verified and user_email:
            Order.objects.filter(
                user_id='',
                customer_email__iexact=user_email
            ).update(user_id=user_uid)

        orders = Order.objects.filter(user_id=user_uid).prefetch_related('items').order_by('-created_at')
        return Response(OrderSerializer(orders, many=True).data)


class CustomerOrderTrackView(APIView):
    """
    GET /api/orders/track/<str:order_number>/
    Returns order tracking details by order_number or numeric order ID.
    Works for both guest customers and authenticated users without requiring login/signup.
    """
    def get(self, request, order_number):
        clean_num = str(order_number or '').strip()
        if not clean_num:
            return Response({'error': 'Order number is required'}, status=status.HTTP_400_BAD_REQUEST)

        # Lookup by order_number (e.g. ORD-XXXXXX), or by primary key ID if purely numeric
        order = Order.objects.filter(order_number__iexact=clean_num).prefetch_related('items').first()
        if not order and clean_num.isdigit():
            order = Order.objects.filter(pk=int(clean_num)).prefetch_related('items').first()

        if not order:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)

        return Response(OrderSerializer(order).data)



# ─── Admin Authentication & Dashboard Views ───────────────────────────────────

class AdminLoginView(APIView):
    """
    POST /api/admin/login/
    Authenticates store administrator with username/email and password.
    Returns signed session token and admin profile.
    """
    def post(self, request):
        username_or_email = request.data.get('username') or request.data.get('email')
        password = request.data.get('password')

        if not username_or_email or not password:
            return Response(
                {'error': 'Username or email and password are required.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        username_or_email = str(username_or_email).strip()
        User = get_user_model()
        user = None

        # If an email was provided, look up the username
        if '@' in username_or_email:
            user_obj = User.objects.filter(email__iexact=username_or_email).first()
            if user_obj:
                user = authenticate(request, username=user_obj.username, password=password)

        if not user:
            user = authenticate(request, username=username_or_email, password=password)

        if not user or not (user.is_staff or user.is_superuser):
            return Response(
                {'error': 'Invalid administrator credentials or unauthorized access.'},
                status=status.HTTP_401_UNAUTHORIZED
            )

        # Generate a signed timestamped token valid for 24h
        token_payload = f"{user.id}:{user.username}"
        signed_token = admin_signer.sign(token_payload)

        return Response({
            'success': True,
            'token': signed_token,
            'user': {
                'id': user.id,
                'username': user.username,
                'email': user.email,
                'name': user.get_full_name() or user.username,
                'is_staff': user.is_staff,
                'is_superuser': user.is_superuser,
            },
            'message': 'Admin authenticated successfully.'
        })


class AdminVerifyTokenView(APIView):
    """
    POST /api/admin/verify/
    Verifies admin session token validity.
    """
    def post(self, request):
        token = request.data.get('token')
        if not token:
            return Response({'valid': False, 'error': 'Token missing'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            val = admin_signer.unsign(token, max_age=86400)  # 24 hours
            parts = val.split(':', 1)
            user_id = parts[0]
            User = get_user_model()
            user = User.objects.filter(id=user_id, is_staff=True).first()
            if not user:
                return Response({'valid': False, 'error': 'Admin user not found'}, status=status.HTTP_401_UNAUTHORIZED)
            return Response({'valid': True, 'username': user.username, 'email': user.email})
        except (BadSignature, SignatureExpired):
            return Response({'valid': False, 'error': 'Session expired or invalid signature'}, status=status.HTTP_401_UNAUTHORIZED)


class AdminStatsView(APIView):
    """
    GET /api/admin/stats/
    Returns real-time aggregated metrics for the luxury admin dashboard.
    """
    def get(self, request):
        orders = Order.objects.all()
        products = Product.objects.all()

        total_revenue = orders.exclude(status='cancelled').aggregate(total=Sum('total_amount'))['total'] or Decimal('0.00')
        total_orders = orders.count()
        total_products = products.count()
        low_stock_count = products.filter(stock_quantity__lte=15).count()

        # Status breakdown
        status_counts = {
            'pending': orders.filter(status='pending').count(),
            'processing': orders.filter(status='processing').count(),
            'shipped': orders.filter(status='shipped').count(),
            'delivered': orders.filter(status='delivered').count(),
            'cancelled': orders.filter(status='cancelled').count(),
        }

        # Recent 5 orders
        recent_orders = OrderSerializer(orders.order_by('-created_at')[:5], many=True).data
        
        # Recent products
        recent_products = ProductListSerializer(products.order_by('-created_at')[:5], many=True).data

        from django.db import connection
        db_engine = connection.settings_dict.get('ENGINE', '')
        is_postgres = 'postgresql' in db_engine
        db_type = 'Supabase PostgreSQL' if is_postgres else 'SQLite'

        response = Response({
            'database': db_type,
            'is_postgres': is_postgres,
            'total_revenue': float(total_revenue),
            'total_orders': total_orders,
            'total_products': total_products,
            'low_stock_count': low_stock_count,
            'status_counts': status_counts,
            'recent_orders': recent_orders,
            'recent_products': recent_products,
        })
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response


def save_base64_image_if_needed(image_str, product_id=None):
    """
    If image_str is a base64 data URI (data:image/...), uploads it to Supabase Storage
    and returns the canonical public URL.

    If it is already an absolute HTTPS URL (e.g. already a Supabase CDN URL), return as-is.
    If it is a local /media/ or /products/ path (legacy), log a warning and return as-is
    (the caller should migrate these to Supabase separately).

    NEVER saves to the local Django filesystem for permanent storage.
    """
    from .storage import upload_base64_product_image, get_product_image_public_url

    if not image_str or not isinstance(image_str, str):
        return image_str

    # Blob URLs are temporary browser-local references — never store them
    if image_str.startswith('blob:'):
        logger.error(
            "Attempted to save a blob: URL as a permanent image reference — rejected. "
            "The frontend must upload the file before saving the product."
        )
        return ''

    # base64 data URI — upload to Supabase Storage
    if image_str.startswith('data:image'):
        try:
            storage_path = upload_base64_product_image(
                image_str, product_id=product_id, image_type='primary'
            )
            public_url = get_product_image_public_url(storage_path)
            logger.info(
                "Uploaded base64 image to Supabase Storage: %s -> %s", storage_path, public_url
            )
            return public_url
        except Exception as e:
            logger.error("Failed to upload base64 image to Supabase Storage: %s", str(e))
            # Return empty string — do NOT save to local filesystem
            # The caller should handle the missing URL gracefully
            return ''

    # Already a valid public HTTPS URL — return as-is
    if image_str.startswith('https://') or image_str.startswith('http://'):
        if 'localhost' in image_str or '127.0.0.1' in image_str:
            logger.warning(
                "Image URL references localhost — not globally accessible: %s", image_str
            )
        return image_str

    # Legacy local paths — return unchanged but log warning
    if image_str.startswith('/media/') or image_str.startswith('/products/'):
        logger.warning(
            "Product image has a local path (%s) — not globally accessible. "
            "Use the /api/admin/upload-image/ endpoint to migrate to Supabase Storage.",
            image_str,
        )

    return image_str


class AdminProductListView(APIView):
    """
    GET /api/admin/products/
    POST /api/admin/products/
    """
    def get(self, request):
        products = Product.objects.select_related('category').prefetch_related('images').all()
        search = request.query_params.get('search')
        if search:
            products = products.filter(
                Q(name__icontains=search) |
                Q(category__name__icontains=search)
            )
        response = Response(ProductSerializer(products, many=True).data)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response

    def post(self, request):
        data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        images_data = data.pop('images', None)
        if images_data is None:
            images_data = data.pop('image_urls', None)
        primary_url = data.get('primary_image_url') or data.get('image')

        # Convert base64 image if passed
        if primary_url:
            primary_url = save_base64_image_if_needed(primary_url)
            data['primary_image_url'] = primary_url

        # Synchronize stock
        data = AdminProductDetailView()._sync_stock_data(None, data)

        # Merge product details (policies, specifications, care instructions)
        data['details'] = merge_product_details(data)

        # Category handling
        cat_id = data.get('category')
        if not cat_id and data.get('category_name'):
            cat, _ = Category.objects.get_or_create(name=data.get('category_name'))
            data['category'] = cat.id

        serializer = AdminProductWriteSerializer(data=data)
        if serializer.is_valid():
            product = serializer.save()

            if primary_url:
                product.primary_image_url = primary_url
                product.save(update_fields=['primary_image_url'])
            elif not product.primary_image_url:
                product.primary_image_url = f"/products/{product.id}/1.jpeg"
                product.save(update_fields=['primary_image_url'])

            sync_product_images(product, images_data, product.primary_image_url)

            response = Response(ProductSerializer(product).data, status=status.HTTP_201_CREATED)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            return response
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def _delete_products(self, request):
        ids = request.data.get('ids') or request.query_params.getlist('id') or request.query_params.getlist('ids')
        if not ids and request.query_params.get('ids'):
            ids = [i.strip() for i in request.query_params.get('ids', '').split(',') if i.strip()]
        if ids:
            cleaned_ids = [int(i) for i in ids if str(i).isdigit()]
            deleted_count, _ = Product.objects.filter(id__in=cleaned_ids).delete()
            response = Response({'message': f'{deleted_count} products deleted successfully'}, status=status.HTTP_200_OK)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            return response
        return Response({'error': 'No product IDs provided'}, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request):
        return self._delete_products(request)


class AdminProductBulkDeleteView(APIView):
    """
    POST /api/admin/products/delete/
    DELETE /api/admin/products/delete/
    Resilient endpoint for bulk deletion of products (handles proxies that strip DELETE bodies).
    """
    def post(self, request):
        return AdminProductListView()._delete_products(request)

    def delete(self, request):
        return AdminProductListView()._delete_products(request)



def sync_product_images(product, images_data, primary_url=None):
    """
    Synchronizes ProductImage records and primary_image_url for a product.
    Supports list of string URLs or dicts {image_url: '...'}.
    Also converts base64 image strings into media files automatically.
    """
    url_list = []
    if images_data is not None and isinstance(images_data, list):
        for item in images_data:
            if isinstance(item, str) and item.strip():
                url_list.append(save_base64_image_if_needed(item.strip()))
            elif isinstance(item, dict) and item.get('image_url'):
                url_list.append(save_base64_image_if_needed(item['image_url'].strip()))

    target_primary = primary_url or product.primary_image_url
    if target_primary:
        target_primary = save_base64_image_if_needed(target_primary)

    if not target_primary and url_list:
        target_primary = url_list[0]

    if target_primary and target_primary not in url_list:
        url_list.insert(0, target_primary)

    if url_list:
        ProductImage.objects.filter(product=product).delete()
        for idx, u in enumerate(url_list):
            ProductImage.objects.create(
                product=product,
                image_url=u,
                angle_number=idx + 1,
                is_primary=(u == target_primary or (not target_primary and idx == 0))
            )

    if target_primary and product.primary_image_url != target_primary:
        product.primary_image_url = target_primary
        product.save(update_fields=['primary_image_url'])


def merge_product_details(raw_data, existing_details=None):
    """
    Combines nested and flat policy, shipping, care instructions, and specs into details JSON.
    """
    details = dict(existing_details) if isinstance(existing_details, dict) else {}
    if 'details' in raw_data and isinstance(raw_data['details'], dict):
        details.update(raw_data['details'])

    # Merge top-level fields into details if provided
    for field in ['return_policy', 'dispatch_timeline', 'care_instructions', 'specifications', 'features', 'shipping']:
        if field in raw_data and raw_data[field] is not None:
            details[field] = raw_data[field]

    return details


class AdminProductDetailView(APIView):
    """
    GET /api/admin/products/<id>/
    PUT /api/admin/products/<id>/
    PATCH /api/admin/products/<id>/
    DELETE /api/admin/products/<id>/
    """
    def get(self, request, pk):
        product = get_object_or_404(Product, pk=pk)
        response = Response(ProductSerializer(product).data)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def _sync_stock_data(self, product, raw_data):
        data = raw_data.copy() if hasattr(raw_data, 'copy') else dict(raw_data)
        if 'stock_quantity' in data:
            try:
                qty = int(data['stock_quantity'])
                if qty <= 0:
                    data['stock_quantity'] = 0
                    data['in_stock'] = False
                elif 'in_stock' not in data:
                    data['in_stock'] = True
            except (ValueError, TypeError):
                pass
        if data.get('in_stock') is False:
            data['stock_quantity'] = 0
        elif data.get('in_stock') is True:
            if 'stock_quantity' in data:
                try:
                    if int(data['stock_quantity']) <= 0:
                        data['stock_quantity'] = 10
                except (ValueError, TypeError):
                    pass
            elif product and product.stock_quantity <= 0:
                data['stock_quantity'] = 10
        return data

    def patch(self, request, pk):
        product = get_object_or_404(Product, pk=pk)
        data = self._sync_stock_data(product, request.data)
        data['details'] = merge_product_details(data, product.details)

        # Handle category if category_name given
        cat_id = data.get('category')
        if not cat_id and data.get('category_name'):
            cat, _ = Category.objects.get_or_create(name=data.get('category_name'))
            data['category'] = cat.id

        images_data = data.pop('images', None)
        if images_data is None:
            images_data = data.pop('image_urls', None)
        primary_url = data.get('primary_image_url') or data.get('image')
        if primary_url:
            primary_url = save_base64_image_if_needed(primary_url)
            data['primary_image_url'] = primary_url

        serializer = AdminProductWriteSerializer(product, data=data, partial=True)
        if serializer.is_valid():
            product = serializer.save()
            sync_product_images(product, images_data, primary_url)
            response = Response(ProductSerializer(product).data)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            return response
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def put(self, request, pk):
        product = get_object_or_404(Product, pk=pk)
        data = self._sync_stock_data(product, request.data)
        data['details'] = merge_product_details(data, product.details)

        cat_id = data.get('category')
        if not cat_id and data.get('category_name'):
            cat, _ = Category.objects.get_or_create(name=data.get('category_name'))
            data['category'] = cat.id

        images_data = data.pop('images', None)
        if images_data is None:
            images_data = data.pop('image_urls', None)
        primary_url = data.get('primary_image_url') or data.get('image')
        if primary_url:
            primary_url = save_base64_image_if_needed(primary_url)
            data['primary_image_url'] = primary_url

        serializer = AdminProductWriteSerializer(product, data=data)
        if serializer.is_valid():
            product = serializer.save()
            sync_product_images(product, images_data, primary_url)
            response = Response(ProductSerializer(product).data)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            return response
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, pk):
        product = get_object_or_404(Product, pk=pk)
        product.delete()
        response = Response({'message': 'Product deleted successfully'}, status=status.HTTP_204_NO_CONTENT)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def post(self, request, pk):
        return self.delete(request, pk)


class AdminImageUploadView(APIView):
    """
    POST /api/admin/upload-image/

    Uploads a product image (multipart file or base64 data URI) directly to
    Supabase Storage (product-images bucket). Returns a globally accessible
    public URL that works on any device, browser, or network.

    ATOMIC UPLOAD FLOW (enforced here):
      STEP 1: Receive image from admin frontend
      STEP 2: Validate MIME type, extension, file size, and magic bytes
      STEP 3: Upload to Supabase Storage with versioned path
      STEP 4: Verify upload succeeded
      STEP 5: Return canonical storage_path + public_url to frontend
      (Frontend then calls PATCH /api/admin/products/{id}/ with this URL)

    Returns:
      { 'url': 'https://<supabase>/storage/v1/object/public/product-images/...',
        'storage_path': 'products/tmp/primary-abc12345.jpg',
        'bucket': 'product-images' }

    On failure: returns 4xx/5xx with clear error message.
    NEVER saves to the local Django filesystem.
    NEVER modifies the product record — that is the frontend's responsibility
    after receiving the URL from this endpoint.
    """
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    renderer_classes = [JSONRenderer]  # Force JSON responses, never HTML

    def post(self, request):
        try:
            from .storage import (
                validate_product_image,
                upload_product_image_to_supabase,
                build_versioned_storage_path,
                get_product_image_public_url,
                upload_base64_product_image,
                PRODUCT_IMAGES_BUCKET,
            )
        except ImportError as e:
            logger.critical("Failed to import storage module: %s", str(e))
            return Response({
                'error': 'Server configuration error. Storage module is not available. Contact administrator.',
                'code': 'STORAGE_MODULE_ERROR'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        product_id = request.data.get('product_id') or request.query_params.get('product_id') or 'tmp'
        image_type = request.data.get('image_type', 'primary')

        try:
            # ── Case 1: Multipart file upload ──────────────────────────────
            file_obj = request.FILES.get('image') or request.FILES.get('file')
            if not file_obj and request.FILES:
                file_obj = list(request.FILES.values())[0]

            if file_obj:
                try:
                    file_bytes = b''.join(file_obj.chunks())
                    original_filename = getattr(file_obj, 'name', 'product.jpg')

                    # Step 2: Validate
                    ext, content_type = validate_product_image(file_bytes, original_filename)

                    # Step 3: Build versioned path and upload to Supabase Storage
                    path_base = build_versioned_storage_path(product_id, image_type)
                    storage_path = upload_product_image_to_supabase(
                        file_bytes, ext, content_type, path_base
                    )

                    # Step 4: Generate canonical public URL
                    public_url = get_product_image_public_url(storage_path)

                    logger.info(
                        "Admin uploaded product image: product_id=%s storage_path=%s",
                        product_id, storage_path,
                    )

                    return Response({
                        'success': True,
                        'url': public_url,
                        'storage_path': storage_path,
                        'bucket': PRODUCT_IMAGES_BUCKET,
                        'filename': os.path.basename(storage_path),
                    }, status=status.HTTP_201_CREATED)

                except ValueError as e:
                    return Response({
                        'success': False,
                        'error': str(e),
                        'code': 'VALIDATION_ERROR'
                    }, status=status.HTTP_400_BAD_REQUEST)
                except RuntimeError as e:
                    logger.error("Product image upload failed for product_id=%s: %s", product_id, str(e))
                    return Response({
                        'success': False,
                        'error': str(e),
                        'code': 'UPLOAD_ERROR'
                    }, status=status.HTTP_503_SERVICE_UNAVAILABLE)
                except Exception as e:
                    logger.exception("Unexpected error during product image upload: %s", str(e))
                    return Response({
                        'success': False,
                        'error': 'Image upload failed. Your existing image has not been changed.',
                        'code': 'INTERNAL_ERROR',
                        'detail': str(e) if settings.DEBUG else None
                    }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            # ── Case 2: base64 data URI in JSON body ───────────────────────
            base64_data = request.data.get('image_data') or request.data.get('image')
            if base64_data and isinstance(base64_data, str) and 'base64,' in base64_data:
                try:
                    storage_path = upload_base64_product_image(
                        base64_data, product_id=product_id, image_type=image_type
                    )
                    public_url = get_product_image_public_url(storage_path)

                    return Response({
                        'success': True,
                        'url': public_url,
                        'storage_path': storage_path,
                        'bucket': PRODUCT_IMAGES_BUCKET,
                        'filename': os.path.basename(storage_path),
                    }, status=status.HTTP_201_CREATED)

                except (ValueError, RuntimeError) as e:
                    return Response({
                        'success': False,
                        'error': str(e),
                        'code': 'BASE64_UPLOAD_ERROR'
                    }, status=status.HTTP_400_BAD_REQUEST)
                except Exception as e:
                    logger.exception("Unexpected error during base64 image upload: %s", str(e))
                    return Response({
                        'success': False,
                        'error': 'Image upload failed. Your existing image has not been changed.',
                        'code': 'INTERNAL_ERROR',
                        'detail': str(e) if settings.DEBUG else None
                    }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            return Response({
                'success': False,
                'error': 'No image file or data provided. Send a multipart file or base64 data URI.',
                'code': 'NO_IMAGE_PROVIDED'
            }, status=status.HTTP_400_BAD_REQUEST)
        
        except Exception as e:
            # Catch-all for ANY unhandled exception to ensure JSON response
            logger.exception("Critical unhandled error in image upload endpoint: %s", str(e))
            return Response({
                'success': False,
                'error': 'An unexpected server error occurred. Please try again or contact support.',
                'code': 'CRITICAL_ERROR',
                'detail': str(e) if settings.DEBUG else None
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class AdminVideoUploadView(APIView):
    """
    POST /api/admin/upload-video/

    Uploads a video reel (MP4, WebM, QuickTime MOV, M4V, OGG) up to 60MB directly to
    Supabase Storage (product-images bucket, under videos/). Returns a globally accessible
    public CDN URL that works across all devices, browsers, and operating systems.
    """
    parser_classes = [MultiPartParser, FormParser]
    renderer_classes = [JSONRenderer]  # Force JSON responses

    def post(self, request):
        from .storage import _get_supabase_url, _get_service_role_headers, PRODUCT_IMAGES_BUCKET

        file_obj = request.FILES.get('video') or request.FILES.get('file') or request.FILES.get('image')
        if not file_obj and request.FILES:
            file_obj = list(request.FILES.values())[0]

        if not file_obj:
            return Response({'error': 'No video file provided. Please select a video file.'}, status=status.HTTP_400_BAD_REQUEST)

        # Size check (up to 60MB)
        max_size = 60 * 1024 * 1024
        file_size = getattr(file_obj, 'size', 0)
        if file_size > max_size:
            return Response({
                'error': f'Video size ({round(file_size / (1024 * 1024), 1)} MB) exceeds the 60 MB limit.'
            }, status=status.HTTP_400_BAD_REQUEST)

        # Extension check
        original_name = getattr(file_obj, 'name', 'reel.mp4')
        ext = os.path.splitext(original_name)[1].lower() if original_name else '.mp4'
        allowed_video_exts = {'.mp4', '.webm', '.mov', '.m4v', '.ogg'}
        if ext not in allowed_video_exts:
            return Response({
                'error': 'Unsupported video format. Please upload MP4, WebM, or MOV format.'
            }, status=status.HTTP_400_BAD_REQUEST)

        content_type_map = {
            '.mp4': 'video/mp4',
            '.webm': 'video/webm',
            '.mov': 'video/quicktime',
            '.m4v': 'video/mp4',
            '.ogg': 'video/ogg',
        }
        content_type = getattr(file_obj, 'content_type', '') or content_type_map.get(ext, 'video/mp4')
        if content_type not in content_type_map.values():
            content_type = content_type_map.get(ext, 'video/mp4')

        try:
            file_bytes = b''.join(file_obj.chunks())
            supabase_url = _get_supabase_url()
            headers = _get_service_role_headers()

            if not supabase_url or not headers:
                raise RuntimeError("Supabase Storage credentials are not configured on the server.")

            unique_id = uuid.uuid4().hex[:12]
            storage_path = f"videos/reel-{unique_id}{ext}"
            upload_url = f"{supabase_url}/storage/v1/object/{PRODUCT_IMAGES_BUCKET}/{storage_path}"

            req_headers = dict(list(headers.items()) + [
                ('Content-Type', content_type),
                ('x-upsert', 'true'),
                ('Cache-Control', 'max-age=31536000'),
            ])

            res = requests.post(upload_url, data=file_bytes, headers=req_headers, timeout=120)
            if res.status_code in (200, 201):
                public_url = f"{supabase_url}/storage/v1/object/public/{PRODUCT_IMAGES_BUCKET}/{storage_path}"
                logger.info("Admin uploaded video reel: storage_path=%s", storage_path)
                return Response({
                    'url': public_url,
                    'storage_path': storage_path,
                    'bucket': PRODUCT_IMAGES_BUCKET,
                    'filename': os.path.basename(storage_path),
                }, status=status.HTTP_201_CREATED)
            else:
                logger.error("Supabase Storage video upload failed (%s): %s", res.status_code, res.text)
                return Response({
                    'error': f'Supabase Storage rejected video upload: {res.text}'
                }, status=status.HTTP_502_BAD_GATEWAY)

        except Exception as e:
            logger.exception("Unexpected error uploading video reel: %s", str(e))
            return Response({'error': f'Video upload failed: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class AdminImageHealthView(APIView):
    """
    GET /api/admin/system/image-health/

    Returns a health report for all product images:
    - total_products: total number of products
    - products_with_images: products that have any image URL
    - missing_images: count of products whose image URL returns HTTP 4xx
    - legacy_images: products with local/localhost/media paths (not globally accessible)
    - cloud_images: products with Supabase Storage paths (correct architecture)
    - broken_details: list of products with broken or legacy image references

    Only accessible by authenticated admin.
    """
    renderer_classes = [JSONRenderer]  # Force JSON responses
    
    def get(self, request):
        try:
            from .storage import (
                is_legacy_local_path, is_supabase_storage_path, check_storage_object_accessible
            )
        except ImportError as e:
            return Response({
                'error': 'Storage module import failed',
                'detail': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        products = Product.objects.prefetch_related('images').all()
        total = products.count()

        cloud_count = 0
        legacy_count = 0
        missing_count = 0
        no_image_count = 0
        broken_details = []

        for product in products:
            primary = product.primary_image_url or ''

            if not primary:
                no_image_count += 1
                broken_details.append({
                    'id': product.id,
                    'name': product.name,
                    'issue': 'NO_IMAGE',
                    'path': '',
                })
                continue

            if is_legacy_local_path(primary):
                legacy_count += 1
                broken_details.append({
                    'id': product.id,
                    'name': product.name,
                    'issue': 'LEGACY_LOCAL_PATH',
                    'path': primary,
                })
            elif is_supabase_storage_path(primary):
                cloud_count += 1
            # else: external URL (e.g., CDN, old Supabase full URL)

        products_with_images = total - no_image_count

        return Response({
            'total_products': total,
            'products_with_images': products_with_images,
            'cloud_images': cloud_count,
            'legacy_images': legacy_count,
            'no_image': no_image_count,
            'broken_details': broken_details[:50],  # Limit to 50 for performance
            'recommendation': (
                'All products have cloud-hosted images.' if legacy_count == 0 and no_image_count == 0
                else f'{legacy_count} product(s) have local paths that are not globally accessible. '
                     f'Re-upload their images through the admin panel to fix.'
            ),
        })


class AdminOrderListView(APIView):
    """
    GET /api/admin/orders/
    """
    def get(self, request):
        orders = Order.objects.prefetch_related('items', 'manual_payment_verifications').all().order_by('-created_at')
        status_filter = request.query_params.get('status')
        if status_filter and status_filter != 'all':
            orders = orders.filter(status=status_filter.lower())

        search = request.query_params.get('search')
        if search:
            orders = orders.filter(
                Q(order_number__icontains=search) |
                Q(customer_name__icontains=search) |
                Q(customer_email__icontains=search)
            )

        response = Response(OrderSerializer(orders, many=True).data)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response

    def _delete_orders(self, request):
        ids = request.data.get('ids') or request.query_params.getlist('id')
        if ids:
            orders_qs = Order.objects.filter(
                Q(id__in=[int(i) for i in ids if str(i).isdigit()]) |
                Q(order_number__in=[str(i) for i in ids])
            )
            try:
                from shipping.models import Shipment
                Shipment.objects.filter(order__in=orders_qs).delete()
            except Exception as e:
                logger.warning("Could not delete associated shipments for orders %s: %s", ids, str(e))

            try:
                from payments.models import PaymentVerification, PaymentTransaction
                PaymentVerification.objects.filter(order__in=orders_qs).delete()
                PaymentTransaction.objects.filter(order__in=orders_qs).delete()
            except Exception as e:
                logger.warning("Could not delete payments for orders %s: %s", ids, str(e))

            deleted_count, _ = orders_qs.delete()
            response = Response({'success': True, 'message': f'{deleted_count} orders deleted successfully'}, status=status.HTTP_200_OK)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            return response
        return Response({'error': 'No order IDs provided'}, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request):
        return self._delete_orders(request)

    def post(self, request):
        return self._delete_orders(request)


class AdminOrderDetailView(APIView):
    """
    GET /api/admin/orders/<id>/
    PATCH /api/admin/orders/<id>/
    DELETE /api/admin/orders/<id>/
    POST /api/admin/orders/<id>/delete/
    """
    def _get_order(self, identifier):
        if str(identifier).isdigit():
            order = Order.objects.filter(Q(id=int(identifier)) | Q(order_number=str(identifier))).first()
        else:
            order = Order.objects.filter(order_number=str(identifier)).first()
        if not order:
            return None
        return order

    def get(self, request, pk=None, identifier=None):
        target = pk if pk is not None else identifier
        order = self._get_order(target)
        if not order:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        response = Response(OrderSerializer(order).data)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def patch(self, request, pk=None, identifier=None):
        target = pk if pk is not None else identifier
        order = self._get_order(target)
        if not order:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        new_status = request.data.get('status')
        if new_status:
            order.status = new_status
            pv_qs = getattr(order, 'manual_payment_verifications', None)
            if new_status == 'awaiting_payment_verification':
                order.payment_status = 'pending_verification'
                if pv_qs is not None:
                    pv_qs.all().update(status='pending_verification', rejection_reason='')
            elif new_status == 'confirmed':
                pm = str(order.payment_method or '').strip().lower()
                is_cod = ('cod' in pm) or ('cash on delivery' in pm)
                if not is_cod:
                    order.payment_status = 'paid'
                    if pv_qs is not None:
                        pv_qs.all().update(status='paid', rejection_reason='')
            elif new_status == 'cancelled':
                if pv_qs is not None:
                    pv_qs.all().update(status='rejected')

        if 'notes' in request.data:
            order.notes = request.data.get('notes')
        order.save()
        response = Response(OrderSerializer(order).data)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def _delete_single_order(self, request, target):
        order = self._get_order(target)
        if not order:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)
        try:
            from shipping.models import Shipment
            Shipment.objects.filter(order=order).delete()
        except Exception as e:
            logger.warning("Could not delete associated shipment for order %s: %s", target, str(e))

        try:
            from payments.models import PaymentVerification, PaymentTransaction
            PaymentVerification.objects.filter(order=order).delete()
            PaymentTransaction.objects.filter(order=order).delete()
        except Exception as e:
            logger.warning("Could not delete payments for order %s: %s", target, str(e))

        order.delete()
        response = Response({'success': True, 'message': 'Order deleted successfully'}, status=status.HTTP_200_OK)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def delete(self, request, pk=None, identifier=None):
        target = pk if pk is not None else identifier
        return self._delete_single_order(request, target)

    def post(self, request, pk=None, identifier=None):
        target = pk if pk is not None else identifier
        return self._delete_single_order(request, target)


# ─── Store Policy Management Views ──────────────────────────────────────────

DEFAULT_POLICIES = {
    'return': {
        'key': 'return',
        'title': 'Return & Refund Policy',
        'badge_label': 'Strict Policy',
        'last_updated': '04-09-2026',
        'intro': "Thank you for shopping at Jewels 'n' Joys.",
        'highlight_notice': "We follow a strict no refund, return, or exchange policy. Once an order is placed, it cannot be canceled, modified, or returned.",
        'unboxing_requirement': "A full 360-degree unboxing video with no cuts or edits is mandatory to process any complaints. Without this video, we will not be able to assist you.",
        'reporting_hours': 24,
        'rules': [
            {"title": "24-Hour Reporting Window", "text": "If you receive a damaged or incorrect product, you must report the issue within 24 hours of delivery."},
            {"title": "Mandatory 360° Unboxing Video", "text": "A full 360-degree unboxing video with no cuts or edits is mandatory to process any complaints. Without this video, we will not be able to assist you."},
            {"title": "Approval & Replacement", "text": "If your complaint is verified and approved, we may provide a replacement for the damaged product."}
        ],
        'support_email': 'jewelsnjoy25@gmail.com',
        'support_phone': '+91 7251070150',
    },
    'shipping': {
        'key': 'shipping',
        'title': 'Shipping & Delivery Policy',
        'badge_label': 'Fast & Reliable',
        'last_updated': '04-09-2026',
        'intro': "We deliver our luxury jewellery pieces safely across all serviceable pin codes in India.",
        'dispatch_days': '1–3 working days (Mon–Fri)',
        'standard_delivery': '6 to 8 business days',
        'express_delivery': '3 to 4 business days',
        'free_shipping_threshold': 999,
        'partner_note': 'Orders dispatched via premier courier services with tracking provided on order confirmation.',
        'support_email': 'jewelsnjoy25@gmail.com',
        'support_phone': '+91 7251070150',
    },
    'privacy': {
        'key': 'privacy',
        'title': 'Privacy Policy',
        'badge_label': 'Data Protected',
        'last_updated': '04-09-2026',
        'intro': "Your privacy and personal data are respected and safeguarded at Jewels 'n' Joys.",
        'summary': "We use customer names, shipping addresses, and contact details strictly for order fulfillment, dispatch updates, and customer support. We never sell your personal data.",
        'support_email': 'jewelsnjoy25@gmail.com',
    }
}


class StorePolicyView(APIView):
    """
    GET /api/policies/
    Public view returning store policies with defaults if not configured in DB.
    """
    def get(self, request):
        policies = {}
        for key, default_data in DEFAULT_POLICIES.items():
            db_pol = StorePolicy.objects.filter(key=key).first()
            if db_pol and db_pol.data:
                merged = {**default_data, **db_pol.data}
                if db_pol.last_updated and not merged.get('last_updated'):
                    merged['last_updated'] = db_pol.last_updated
                if db_pol.title and not merged.get('title'):
                    merged['title'] = db_pol.title
                if db_pol.badge_label and not merged.get('badge_label'):
                    merged['badge_label'] = db_pol.badge_label
                policies[key] = merged
            else:
                policies[key] = default_data
        response = Response(policies)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response


class AdminStorePolicyView(APIView):
    """
    GET /api/admin/policies/
    POST / PUT / PATCH /api/admin/policies/
    Admin view for reading and updating site-wide policies.
    """
    def get(self, request):
        policies = {}
        for key, default_data in DEFAULT_POLICIES.items():
            db_pol = StorePolicy.objects.filter(key=key).first()
            if db_pol and db_pol.data:
                merged = {**default_data, **db_pol.data}
                if db_pol.last_updated and not merged.get('last_updated'):
                    merged['last_updated'] = db_pol.last_updated
                if db_pol.title and not merged.get('title'):
                    merged['title'] = db_pol.title
                if db_pol.badge_label and not merged.get('badge_label'):
                    merged['badge_label'] = db_pol.badge_label
                policies[key] = merged
            else:
                policies[key] = default_data
        response = Response(policies)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def post(self, request):
        payload = request.data
        updated_policies = {}

        if 'key' in payload and 'data' in payload:
            key = payload['key']
            data = payload['data']
            sp, _ = StorePolicy.objects.get_or_create(key=key)
            sp.title = payload.get('title') or sp.title or DEFAULT_POLICIES.get(key, {}).get('title', '')
            sp.badge_label = payload.get('badge_label') or sp.badge_label or DEFAULT_POLICIES.get(key, {}).get('badge_label', '')
            sp.last_updated = payload.get('last_updated') or sp.last_updated or 'Today'
            sp.data = data
            sp.save()
            updated_policies[key] = {**DEFAULT_POLICIES.get(key, {}), **sp.data}
        else:
            for k, val in payload.items():
                if isinstance(val, dict):
                    sp, _ = StorePolicy.objects.get_or_create(key=k)
                    sp.title = val.get('title') or sp.title or DEFAULT_POLICIES.get(k, {}).get('title', '')
                    sp.badge_label = val.get('badge_label') or sp.badge_label or DEFAULT_POLICIES.get(k, {}).get('badge_label', '')
                    sp.last_updated = val.get('last_updated') or sp.last_updated or 'Today'
                    sp.data = val
                    sp.save()
                    updated_policies[k] = {**DEFAULT_POLICIES.get(k, {}), **val}

        response = Response({'message': 'Policies updated successfully', 'policies': updated_policies})
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def put(self, request):
        return self.post(request)

    def patch(self, request):
        return self.post(request)


# ─── Store Customization Views (Hero & Announcement Bar) ─────────────────────

DEFAULT_CUSTOMIZATIONS = {
    'announcement_bar': {
        'enabled': True,
        'background_color': '#2B211D',
        'text_color': '#F5EDE2',
        'speed_seconds': 25,
        'messages': [
            {'id': '1', 'icon': '💳', 'text': 'COD and Prepaid all payment methods are available'},
            {'id': '2', 'icon': '🎁', 'text': 'Free gifts on every order'},
            {'id': '3', 'icon': '🚚', 'text': 'Free delivery on order above 999rs'},
        ]
    },
    'hero': {
        'eyebrow': 'Handcrafted Elegance',
        'heading_prefix': 'Jewellery That Tells',
        'heading_accent': 'Your',
        'heading_suffix': 'Story',
        'description': 'Timeless, anti-tarnish pieces thoughtfully designed to elevate your everyday moments.',
        'primary_cta_text': 'Explore Collection',
        'primary_cta_link': '/shop',
        'secondary_cta_text': 'View Necklaces',
        'secondary_cta_link': '/shop?category=Necklaces',
        'image_url': '',
        'image_alt': "Handcrafted Gemstone Necklaces Collection - Jewels 'n' Joys",
        'secondary_image_url': '/banners/mystery-box-banner.jpg',
        'secondary_image_alt': "Mystery Jewellery Box - Mini, Classic & Premium Boxes",
    },
    'video_reels': {
        'enabled': True,
        'eyebrow': 'Jewellery in Motion',
        'heading': "See Jewels 'n' Joys in Real Life",
        'description': "Witness the mirror-like polish, waterproof resistance, and subtle movement of our handcrafted pieces.",
        'videos': [
            {
                'id': 'reel-1',
                'src': '/videos/1.mp4',
                'title': 'Signature Radiance',
                'tag': '18K Gold Plated',
                'desc': 'Crafted with premium PVD coating for everlasting warmth and brilliance.',
            },
            {
                'id': 'reel-2',
                'src': '/videos/2.mp4',
                'title': 'Waterproof Perfection',
                'tag': 'Anti-Tarnish',
                'desc': 'Shower, swim, and live freely without losing your golden glow.',
            },
            {
                'id': 'reel-3',
                'src': '/videos/3.mp4',
                'title': 'Handcrafted Artistry',
                'tag': 'Bespoke Design',
                'desc': 'Delicate stone settings designed for effortless everyday layering.',
            },
            {
                'id': 'reel-4',
                'src': '/videos/4.mp4',
                'title': 'Unboxing The Joy',
                'tag': 'Luxury Boxed',
                'desc': 'Delivered in our signature keepsake box, ready to gift or treasure.',
            },
            {
                'id': 'reel-5',
                'src': '/videos/5.mp4',
                'title': 'Everyday Sparkle',
                'tag': 'Daily Luxury',
                'desc': 'Effortless elegance designed to seamlessly complement your daily style.',
            },
        ],
    },
}


class StoreCustomizationView(APIView):
    """
    GET /api/customization/
    Public view returning store customization settings (hero, announcement bar, etc.)
    """
    def get(self, request):
        customization = {}
        for key, default_data in DEFAULT_CUSTOMIZATIONS.items():
            db_item = StoreCustomization.objects.filter(key=key).first()
            if db_item and db_item.data:
                customization[key] = {**default_data, **db_item.data}
            else:
                customization[key] = default_data
        response = Response(customization)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response


class AdminStoreCustomizationView(APIView):
    """
    GET /api/admin/customization/
    POST / PUT / PATCH /api/admin/customization/
    Admin view for reading and updating homepage and store customizations.
    """
    def get(self, request):
        customization = {}
        for key, default_data in DEFAULT_CUSTOMIZATIONS.items():
            db_item = StoreCustomization.objects.filter(key=key).first()
            if db_item and db_item.data:
                customization[key] = {**default_data, **db_item.data}
            else:
                customization[key] = default_data
        response = Response(customization)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def post(self, request):
        payload = request.data
        updated_customization = {}

        if 'key' in payload and 'data' in payload:
            key = payload['key']
            data = payload['data']
            sc, _ = StoreCustomization.objects.get_or_create(key=key)
            sc.title = payload.get('title', sc.title or key.replace('_', ' ').title())
            sc.data = data
            sc.save()
            updated_customization[key] = {**DEFAULT_CUSTOMIZATIONS.get(key, {}), **sc.data}
        else:
            for k, val in payload.items():
                if isinstance(val, dict):
                    sc, _ = StoreCustomization.objects.get_or_create(key=k)
                    sc.title = val.get('title', sc.title or k.replace('_', ' ').title())
                    sc.data = val
                    sc.save()
                    updated_customization[k] = {**DEFAULT_CUSTOMIZATIONS.get(k, {}), **val}

        response = Response({'message': 'Customization updated successfully', 'customization': updated_customization})
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        return response

    def put(self, request):
        return self.post(request)

    def patch(self, request):
        return self.post(request)





# ─── Admin Review Management Views ────────────────────────────────────────────

class AdminReviewListView(APIView):
    """
    GET /api/admin/reviews/
    Returns all reviews for admin moderation and management.
    """
    def get(self, request):
        reviews = Review.objects.select_related('product', 'order').all().order_by('-created_at')
        
        # Filter by approval status
        approval_status = request.query_params.get('approval_status')
        if approval_status == 'approved':
            reviews = reviews.filter(is_approved=True)
        elif approval_status == 'pending':
            reviews = reviews.filter(is_approved=False)
        
        # Filter by verification status
        verified = request.query_params.get('verified')
        if verified == 'true':
            reviews = reviews.filter(is_verified_buyer=True)
        elif verified == 'false':
            reviews = reviews.filter(is_verified_buyer=False)
        
        # Filter by product
        product_id = request.query_params.get('product_id')
        if product_id:
            reviews = reviews.filter(product_id=product_id)
        
        # Search
        search = request.query_params.get('search')
        if search:
            reviews = reviews.filter(
                Q(author_name__icontains=search) |
                Q(comment__icontains=search) |
                Q(product__name__icontains=search)
            )
        
        serializer = ReviewSerializer(reviews, many=True, context={'request': request})
        return Response({
            'count': reviews.count(),
            'results': serializer.data
        })


class AdminReviewDetailView(APIView):
    """
    GET /api/admin/reviews/<pk>/
    PATCH /api/admin/reviews/<pk>/
    DELETE /api/admin/reviews/<pk>/
    Admin can moderate, approve, or delete reviews.
    """
    def get(self, request, pk):
        review = get_object_or_404(Review.objects.select_related('product', 'order'), pk=pk)
        serializer = ReviewSerializer(review, context={'request': request})
        return Response(serializer.data)
    
    def patch(self, request, pk):
        review = get_object_or_404(Review, pk=pk)
        
        # Admin can update approval status
        if 'is_approved' in request.data:
            review.is_approved = request.data.get('is_approved')
        
        # Admin can manually mark as verified/unverified
        if 'is_verified_buyer' in request.data:
            review.is_verified_buyer = request.data.get('is_verified_buyer')
        
        # Admin can edit content if needed
        if 'comment' in request.data:
            review.comment = request.data.get('comment')
        if 'title' in request.data:
            review.title = request.data.get('title')
        if 'rating' in request.data:
            review.rating = int(request.data.get('rating'))
        
        review.save()
        serializer = ReviewSerializer(review, context={'request': request})
        return Response(serializer.data)
    
    def delete(self, request, pk):
        review = get_object_or_404(Review, pk=pk)
        product_id = review.product.id
        review.delete()
        return Response({
            'message': 'Review deleted successfully',
            'product_id': product_id
        }, status=status.HTTP_204_NO_CONTENT)


class AdminReviewBulkActionView(APIView):
    """
    POST /api/admin/reviews/bulk-action/
    Bulk approve, disapprove, or delete reviews.
    """
    def post(self, request):
        review_ids = request.data.get('review_ids', [])
        action = request.data.get('action')
        
        if not review_ids or not action:
            return Response({
                'error': 'review_ids and action are required'
            }, status=status.HTTP_400_BAD_REQUEST)
        
        reviews = Review.objects.filter(id__in=review_ids)
        
        if action == 'approve':
            reviews.update(is_approved=True)
            return Response({
                'message': f'{reviews.count()} reviews approved successfully'
            })
        elif action == 'disapprove':
            reviews.update(is_approved=False)
            return Response({
                'message': f'{reviews.count()} reviews disapproved successfully'
            })
        elif action == 'delete':
            count = reviews.count()
            reviews.delete()
            return Response({
                'message': f'{count} reviews deleted successfully'
            })
        else:
            return Response({
                'error': 'Invalid action. Use: approve, disapprove, or delete'
            }, status=status.HTTP_400_BAD_REQUEST)


class AdminReviewStatsView(APIView):
    """
    GET /api/admin/reviews/stats/
    Returns review statistics for admin dashboard.
    """
    def get(self, request):
        from django.db.models import Avg, Count
        
        total_reviews = Review.objects.count()
        approved_reviews = Review.objects.filter(is_approved=True).count()
        pending_reviews = Review.objects.filter(is_approved=False).count()
        verified_reviews = Review.objects.filter(is_verified_buyer=True).count()
        
        avg_rating = Review.objects.filter(is_approved=True).aggregate(Avg('rating'))['rating__avg'] or 0
        
        # Top rated products
        top_products = Product.objects.annotate(
            avg_rating=Avg('reviews__rating'),
            review_count=Count('reviews')
        ).filter(review_count__gt=0).order_by('-avg_rating')[:5]
        
        # Recent reviews
        recent_reviews = Review.objects.select_related('product').order_by('-created_at')[:10]
        
        return Response({
            'total_reviews': total_reviews,
            'approved_reviews': approved_reviews,
            'pending_reviews': pending_reviews,
            'verified_reviews': verified_reviews,
            'average_rating': round(avg_rating, 2),
            'top_products': [{
                'id': p.id,
                'name': p.name,
                'avg_rating': round(p.avg_rating, 1) if p.avg_rating else 0,
                'review_count': p.review_count
            } for p in top_products],
            'recent_reviews': ReviewSerializer(recent_reviews, many=True, context={'request': request}).data
        })


class AdminSupabaseHealthCheckView(APIView):
    """
    GET /api/admin/system/supabase-health/

    Comprehensive Supabase configuration and connectivity diagnostic.
    
    Checks:
    - Environment variables are set
    - Supabase URL is reachable
    - Service role key is valid
    - product-images bucket exists
    - Upload functionality works
    - Public URL generation works
    
    Returns detailed diagnostic information to help troubleshoot HTTP 500 errors.
    """
    renderer_classes = [JSONRenderer]  # Force JSON responses
    
    def get(self, request):
        from django.conf import settings
        import requests
        
        diagnostics = {
            'timestamp': timezone.now().isoformat(),
            'checks': [],
            'overall_status': 'unknown',
            'configuration': {},
            'recommendations': [],
        }
        
        # Check 1: Environment Variables
        supabase_url = getattr(settings, 'SUPABASE_URL', '').rstrip('/')
        supabase_secret = getattr(settings, 'SUPABASE_SECRET_KEY', '') or getattr(settings, 'SUPABASE_SERVICE_ROLE_KEY', '')
        
        if not supabase_url:
            diagnostics['checks'].append({
                'name': 'SUPABASE_URL',
                'status': 'FAIL',
                'message': 'SUPABASE_URL environment variable is not set',
            })
            diagnostics['recommendations'].append('Set SUPABASE_URL in environment variables or backend/.env file')
        else:
            diagnostics['checks'].append({
                'name': 'SUPABASE_URL',
                'status': 'PASS',
                'message': f'Configured: {supabase_url}',
            })
            diagnostics['configuration']['supabase_url'] = supabase_url
        
        if not supabase_secret:
            diagnostics['checks'].append({
                'name': 'SUPABASE_SECRET_KEY',
                'status': 'FAIL',
                'message': 'SUPABASE_SECRET_KEY (service role key) is not set',
            })
            diagnostics['recommendations'].append('Set SUPABASE_SECRET_KEY in environment variables')
        else:
            diagnostics['checks'].append({
                'name': 'SUPABASE_SECRET_KEY',
                'status': 'PASS',
                'message': f'Configured ({len(supabase_secret)} characters)',
            })
            diagnostics['configuration']['secret_key_length'] = len(supabase_secret)
        
        if not supabase_url or not supabase_secret:
            diagnostics['overall_status'] = 'CONFIGURATION_ERROR'
            return Response(diagnostics)
        
        # Check 2: Network Connectivity
        try:
            health_url = f"{supabase_url}/rest/v1/"
            health_response = requests.get(health_url, timeout=5)
            if health_response.status_code in (200, 401, 404):  # Any response means network is OK
                diagnostics['checks'].append({
                    'name': 'Network Connectivity',
                    'status': 'PASS',
                    'message': f'Successfully reached Supabase at {supabase_url}',
                })
            else:
                diagnostics['checks'].append({
                    'name': 'Network Connectivity',
                    'status': 'WARN',
                    'message': f'Unexpected status {health_response.status_code} from Supabase',
                })
        except requests.exceptions.Timeout:
            diagnostics['checks'].append({
                'name': 'Network Connectivity',
                'status': 'FAIL',
                'message': 'Request to Supabase timed out',
            })
            diagnostics['recommendations'].append('Check network connectivity and firewall rules')
        except requests.exceptions.ConnectionError as e:
            diagnostics['checks'].append({
                'name': 'Network Connectivity',
                'status': 'FAIL',
                'message': f'Cannot connect to Supabase: {str(e)}',
            })
            diagnostics['recommendations'].append('Verify SUPABASE_URL is correct and server has internet access')
        except Exception as e:
            diagnostics['checks'].append({
                'name': 'Network Connectivity',
                'status': 'FAIL',
                'message': f'Network check error: {str(e)}',
            })
        
        # Check 3: Storage Bucket Existence
        try:
            headers = {
                'Authorization': f'Bearer {supabase_secret}',
                'apiKey': supabase_secret,
            }
            bucket_url = f"{supabase_url}/storage/v1/bucket/product-images"
            bucket_response = requests.get(bucket_url, headers=headers, timeout=10)
            
            if bucket_response.status_code == 200:
                bucket_data = bucket_response.json()
                diagnostics['checks'].append({
                    'name': 'product-images Bucket',
                    'status': 'PASS',
                    'message': f"Bucket exists (public: {bucket_data.get('public', False)})",
                })
                diagnostics['configuration']['bucket_exists'] = True
                diagnostics['configuration']['bucket_public'] = bucket_data.get('public', False)
            elif bucket_response.status_code == 404:
                diagnostics['checks'].append({
                    'name': 'product-images Bucket',
                    'status': 'FAIL',
                    'message': 'Bucket does not exist',
                })
                diagnostics['recommendations'].append('Create the product-images bucket in Supabase Storage dashboard')
            elif bucket_response.status_code == 401:
                diagnostics['checks'].append({
                    'name': 'product-images Bucket',
                    'status': 'FAIL',
                    'message': 'Service role key is invalid or unauthorized',
                })
                diagnostics['recommendations'].append('Verify SUPABASE_SECRET_KEY is the correct service role key from Supabase dashboard')
            else:
                diagnostics['checks'].append({
                    'name': 'product-images Bucket',
                    'status': 'WARN',
                    'message': f'Unexpected response: HTTP {bucket_response.status_code}',
                })
        except Exception as e:
            diagnostics['checks'].append({
                'name': 'product-images Bucket',
                'status': 'ERROR',
                'message': f'Bucket check failed: {str(e)}',
            })
        
        # Check 4: Storage Module Import
        try:
            from .storage import (
                upload_product_image_to_supabase,
                validate_product_image,
                get_product_image_public_url,
            )
            diagnostics['checks'].append({
                'name': 'Storage Module',
                'status': 'PASS',
                'message': 'Successfully imported storage functions',
            })
        except ImportError as e:
            diagnostics['checks'].append({
                'name': 'Storage Module',
                'status': 'FAIL',
                'message': f'Failed to import storage module: {str(e)}',
            })
            diagnostics['recommendations'].append('Check that products/storage.py exists and has no syntax errors')
        except Exception as e:
            diagnostics['checks'].append({
                'name': 'Storage Module',
                'status': 'ERROR',
                'message': f'Storage module error: {str(e)}',
            })
        
        # Check 5: Test Upload (minimal 1x1 PNG)
        try:
            import base64
            test_png = base64.b64decode(
                'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=='
            )
            test_path = 'products/system-test/health-check.png'
            upload_url = f"{supabase_url}/storage/v1/object/product-images/{test_path}"
            
            upload_response = requests.post(
                upload_url,
                headers={
                    'Authorization': f'Bearer {supabase_secret}',
                    'apiKey': supabase_secret,
                    'Content-Type': 'image/png',
                    'x-upsert': 'true',
                },
                data=test_png,
                timeout=20
            )
            
            if upload_response.status_code in (200, 201):
                public_url = f"{supabase_url}/storage/v1/object/public/product-images/{test_path}"
                diagnostics['checks'].append({
                    'name': 'Test Upload',
                    'status': 'PASS',
                    'message': f'Successfully uploaded test image',
                })
                diagnostics['configuration']['test_image_url'] = public_url
                
                # Verify the uploaded image is publicly accessible
                verify_response = requests.head(public_url, timeout=10)
                if verify_response.status_code == 200:
                    diagnostics['checks'].append({
                        'name': 'Public URL Access',
                        'status': 'PASS',
                        'message': 'Test image is publicly accessible',
                    })
                else:
                    diagnostics['checks'].append({
                        'name': 'Public URL Access',
                        'status': 'WARN',
                        'message': f'Test image uploaded but not accessible (HTTP {verify_response.status_code})',
                    })
                    diagnostics['recommendations'].append('Check bucket public access settings in Supabase Storage')
            else:
                diagnostics['checks'].append({
                    'name': 'Test Upload',
                    'status': 'FAIL',
                    'message': f'Upload failed: HTTP {upload_response.status_code}',
                })
                try:
                    error_detail = upload_response.json()
                    diagnostics['configuration']['upload_error'] = error_detail
                except:
                    diagnostics['configuration']['upload_error'] = upload_response.text
        except Exception as e:
            diagnostics['checks'].append({
                'name': 'Test Upload',
                'status': 'ERROR',
                'message': f'Upload test failed: {str(e)}',
            })
        
        # Determine overall status
        failed_checks = [c for c in diagnostics['checks'] if c['status'] == 'FAIL']
        error_checks = [c for c in diagnostics['checks'] if c['status'] == 'ERROR']
        
        if failed_checks or error_checks:
            diagnostics['overall_status'] = 'UNHEALTHY'
        elif any(c['status'] == 'WARN' for c in diagnostics['checks']):
            diagnostics['overall_status'] = 'DEGRADED'
        else:
            diagnostics['overall_status'] = 'HEALTHY'
        
        return Response(diagnostics)
