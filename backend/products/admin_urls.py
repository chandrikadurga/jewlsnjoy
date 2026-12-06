from django.urls import path
from . import views

urlpatterns = [
    path('login/', views.AdminLoginView.as_view(), name='admin-login'),
    path('verify/', views.AdminVerifyTokenView.as_view(), name='admin-verify'),
    path('stats/', views.AdminStatsView.as_view(), name='admin-stats'),
    path('products/', views.AdminProductListView.as_view(), name='admin-product-list'),
    path('products/delete/', views.AdminProductBulkDeleteView.as_view(), name='admin-product-bulk-delete'),
    path('products/<int:pk>/', views.AdminProductDetailView.as_view(), name='admin-product-detail'),
    path('products/<int:pk>/delete/', views.AdminProductDetailView.as_view(), name='admin-product-delete-pk'),
    path('upload-image/', views.AdminImageUploadView.as_view(), name='admin-image-upload'),
    path('upload-video/', views.AdminVideoUploadView.as_view(), name='admin-video-upload'),
    path('orders/', views.AdminOrderListView.as_view(), name='admin-order-list'),
    path('orders/delete/', views.AdminOrderListView.as_view(), name='admin-order-bulk-delete'),
    path('orders/<int:pk>/', views.AdminOrderDetailView.as_view(), name='admin-order-detail'),
    path('orders/<int:pk>/delete/', views.AdminOrderDetailView.as_view(), name='admin-order-delete-pk'),
    path('orders/<str:identifier>/delete/', views.AdminOrderDetailView.as_view(), name='admin-order-delete-str'),
    path('policies/', views.AdminStorePolicyView.as_view(), name='admin-policies'),
    path('customization/', views.AdminStoreCustomizationView.as_view(), name='admin-customization'),
    # Image health check — detects broken/legacy image references across all products
    path('system/image-health/', views.AdminImageHealthView.as_view(), name='admin-image-health'),
    # Supabase configuration & connectivity diagnostic
    path('system/supabase-health/', views.AdminSupabaseHealthCheckView.as_view(), name='admin-supabase-health'),
]

