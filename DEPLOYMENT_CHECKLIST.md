# Production Deployment Checklist

## ✅ Pre-Deployment Verification

### 1. Supabase Configuration
- [ ] Supabase project created at https://supabase.com
- [ ] `product-images` Storage bucket exists
- [ ] Bucket is set to **Public**
- [ ] Bucket allows image MIME types: `image/jpeg`, `image/png`, `image/webp`, `image/gif`
- [ ] File size limit set to 10 MB

### 2. Environment Variables - Backend
Set these in your hosting platform (Render/Heroku/Vercel):

**Required:**
- [ ] `SECRET_KEY` - 50+ character random string
- [ ] `DEBUG=False`
- [ ] `ALLOWED_HOSTS` - Your production domain(s)
- [ ] `SUPABASE_URL` - Your Supabase project URL
- [ ] `SUPABASE_SECRET_KEY` - Service role key (NOT anon key!)
- [ ] `DATABASE_URL` - Supabase PostgreSQL connection string

**Optional but Recommended:**
- [ ] `RAZORPAY_KEY_ID` - If using online payments
- [ ] `RAZORPAY_KEY_SECRET` - If using online payments  
- [ ] `DELHIVERY_API_TOKEN` - If using Delhivery shipping
- [ ] `CORS_ALLOWED_ORIGINS` - Frontend domain(s)

### 3. Environment Variables - Frontend
Set these in Vercel/Netlify:

- [ ] `VITE_API_BASE_URL` - Backend API URL
- [ ] `VITE_SUPABASE_URL` - Your Supabase project URL
- [ ] `VITE_SUPABASE_ANON_KEY` - Supabase anon key (safe to expose)

### 4. Database Migration
Run these commands after deployment:

```bash
python manage.py migrate
python manage.py collectstatic --no-input
```

### 5. Test Checklist

#### Backend Health Checks
- [ ] `GET /api/admin/system/supabase-health/` - Should return `HEALTHY`
- [ ] `GET /api/admin/stats/` - Should return dashboard statistics
- [ ] `GET /api/products/` - Should return product list

#### Image Upload Test
1. [ ] Log into admin panel
2. [ ] Create a new product
3. [ ] Navigate to "Photos & Angles" (Step 2)
4. [ ] Upload a test image (JPG/PNG)
5. [ ] Verify image appears in gallery
6. [ ] Save product
7. [ ] Reload page - image should still be visible
8. [ ] Check product on storefront - image should display

#### Error Handling Test
- [ ] Upload oversized file (>10MB) - Should show error message
- [ ] Upload non-image file - Should show error message
- [ ] Network interruption - Should recover gracefully

---

## 🔧 Post-Deployment Troubleshooting

### If Images Don't Upload (HTTP 500)

1. **Check Supabase Health:**
```bash
curl -H "X-Admin-Token: YOUR_TOKEN" https://your-backend.com/api/admin/system/supabase-health/
```

2. **Check Backend Logs:**
```bash
# Render
render logs

# Heroku
heroku logs --tail
```

3. **Common Issues:**
- ❌ `SUPABASE_SECRET_KEY is not configured` → Set environment variable
- ❌ `Bucket 'product-images' does not exist` → Create bucket in Supabase
- ❌ `Service role key is invalid` → Verify you're using service_role key, not anon key
- ❌ `Bucket check failed` → Check network connectivity

### If Images Upload But Don't Display

1. **Check if images are publicly accessible:**
```bash
curl -I https://YOUR_PROJECT.supabase.co/storage/v1/object/public/product-images/products/1/test.jpg
```

Should return HTTP 200. If 404:
- Verify bucket is set to **Public** in Supabase Storage settings

2. **Check image health:**
```bash
curl -H "X-Admin-Token: YOUR_TOKEN" https://your-backend.com/api/admin/system/image-health/
```

---

## 🚨 Security Checklist

- [ ] `DEBUG=False` in production
- [ ] `SECRET_KEY` is random and secure (50+ characters)
- [ ] Service role key is NEVER exposed in frontend code
- [ ] `.env` file is NOT committed to Git
- [ ] HTTPS is enabled on production domains
- [ ] CORS is configured correctly (not `CORS_ALLOW_ALL=True`)
- [ ] Admin token is changed from default value

---

## 📊 Monitoring & Maintenance

### Regular Health Checks
Set up automated monitoring for:
- `/api/admin/system/supabase-health/` - Should return 200
- `/api/admin/stats/` - Should return valid data
- `/api/products/` - Should return products

### Backup Strategy
- Supabase provides automatic PostgreSQL backups
- Download backups periodically from Supabase Dashboard → Database → Backups
- Storage files are automatically replicated by Supabase

### Performance Monitoring
- Monitor response times for image uploads (should be < 5 seconds)
- Check for failed uploads in backend logs
- Monitor storage bucket size (Supabase free tier: 1GB)

---

## 🆘 Support & Resources

### Diagnostic Tools
- **Supabase Health:** `/api/admin/system/supabase-health/`
- **Image Health:** `/api/admin/system/image-health/`
- **Admin Stats:** `/api/admin/stats/`

### Documentation
- [Admin Troubleshooting Guide](./ADMIN_TROUBLESHOOTING.md)
- [Backend README](./backend/README.md)
- [Supabase Storage Docs](https://supabase.com/docs/guides/storage)

### Contact
If deployment fails after following this checklist:
1. Run `/api/admin/system/supabase-health/` and save output
2. Check backend logs (last 50 lines)
3. Take screenshots of any errors
4. Contact development team with all above information
