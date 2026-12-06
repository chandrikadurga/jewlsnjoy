# Admin Panel Troubleshooting Guide

## HTTP 500 Error in Photos & Angles Section

### Symptoms
- Error message shows raw HTML: `<!doctype html><html lang="en"><head><title>Server Error (500)</title>...`
- Image upload fails
- Photos section displays server error instead of image gallery

### Root Cause
The HTTP 500 error occurs when the Django backend encounters an unhandled exception during image upload. The most common causes are:

1. **Missing Supabase Configuration** - Service role key not set in production
2. **Network/Connectivity Issues** - Cannot reach Supabase Storage
3. **Missing Dependencies** - Python packages not installed
4. **Bucket Doesn't Exist** - `product-images` bucket not created in Supabase

### Solution

#### Step 1: Run System Diagnostic

Access the comprehensive health check endpoint:
```
GET /api/admin/system/supabase-health/
```

This will check:
- ✅ Environment variables are configured
- ✅ Network connectivity to Supabase
- ✅ Service role key is valid
- ✅ product-images bucket exists
- ✅ Upload functionality works
- ✅ Public URL generation works

#### Step 2: Verify Environment Variables

Check that these are set in your production environment:

**Required:**
- `SUPABASE_URL` - Your Supabase project URL
- `SUPABASE_SECRET_KEY` - Service role key (NOT the anon key!)

**Find them here:**
1. Go to https://supabase.com/dashboard
2. Select your project
3. Settings → API
4. Copy **Project URL** → `SUPABASE_URL`
5. Copy **service_role key** (NOT anon key!) → `SUPABASE_SECRET_KEY`

#### Step 3: Verify Supabase Storage Bucket

1. Go to Supabase Dashboard → Storage
2. Check if `product-images` bucket exists
3. If not, create it:
   - Name: `product-images`
   - Public: **Yes**
   - File size limit: 10 MB
   - Allowed MIME types: `image/jpeg`, `image/png`, `image/webp`, `image/gif`

#### Step 4: Test Upload Locally

Run the diagnostic script:
```bash
cd backend
python test_supabase.py
```

This will:
- Verify credentials
- Check bucket existence
- Upload a test image
- Verify public accessibility

#### Step 5: Check Backend Logs

If deployed on Render/Heroku/Vercel:
```bash
# Render
render logs

# Heroku
heroku logs --tail

# Check for errors like:
- "SUPABASE_SECRET_KEY is not configured"
- "Supabase Storage upload failed"
- "Cannot connect to Supabase Storage"
```

### Prevention

#### For Development:
1. Copy `backend/.env.example` to `backend/.env`
2. Fill in all Supabase credentials
3. Run `python test_supabase.py` before starting work

#### For Production/Deployment:
1. Set all environment variables in your hosting platform
2. NEVER commit `.env` file to Git
3. Use the `/api/admin/system/supabase-health/` endpoint after deployment
4. Monitor backend logs for any configuration errors

---

## Common Error Messages & Solutions

### "Cannot save temporary preview image"
**Cause:** Trying to save a product with blob: or data: URLs  
**Solution:** Upload the image file first, then save the product

### "Image upload failed. Your existing image has not been changed."
**Cause:** Upload to Supabase Storage failed  
**Solution:** Check Supabase configuration and network connectivity

### "Server returned HTML error page (HTTP 500)"
**Cause:** Unhandled exception in Django backend  
**Solution:** Check backend logs and run diagnostic endpoint

### "Could not be stored in cloud. Please check server configuration."
**Cause:** Backend returned a local URL instead of Supabase URL  
**Solution:** Verify SUPABASE_URL and SUPABASE_SECRET_KEY are set correctly

---

## Support Resources

### Health Check Endpoints
- **Supabase Health:** `/api/admin/system/supabase-health/`
- **Image Health:** `/api/admin/system/image-health/`
- **Admin Stats:** `/api/admin/stats/`

### Log Files
- **Backend:** `backend/server.log`
- **Frontend Console:** Browser DevTools → Console

### Contact
If issues persist after following this guide, contact the development team with:
1. Screenshots of the error
2. Output from `/api/admin/system/supabase-health/`
3. Backend logs (last 50 lines)
4. Browser console errors
