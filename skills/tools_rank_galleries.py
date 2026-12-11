import json
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, Page, Browser

# Core memory storage for gallery data
core_memory = {}

def stealth_sync(page: Page) -> None:
    """Apply stealth settings to avoid bot detection"""
    page.evaluate_on_new_document("""
        Object.defineProperty(navigator, 'webdriver', {
            get: () => undefined
        });
    """)
    page.evaluate_on_new_document("""
        window.navigator.chrome = {
            runtime: {}
        };
    """)
    page.evaluate_on_new_document("""
        Object.defineProperty(navigator, 'plugins', {
            get: () => [1, 2, 3, 4, 5]
        });
    """)
    page.evaluate_on_new_document("""
        Object.defineProperty(navigator, 'languages', {
            get: () => ['en-US', 'en']
        });
    """)

def validate_url(url: str) -> bool:
    """Validate if the URL is valid"""
    try:
        result = urlparse(url)
        return all([result.scheme, result.netloc])
    except Exception:
        return False

def extract_image_count(page: Page) -> int:
    """Extract image count from gallery page"""
    image_count = 0
    
    # Method 1: Count img tags
    try:
        img_tags = page.query_selector_all('img')
        image_count = len(img_tags)
    except Exception:
        pass
    
    # Method 2: Look for common gallery data attributes
    try:
        gallery_items = page.query_selector_all('[data-image], [data-src], .gallery-item, .image-item')
        if len(gallery_items) > image_count:
            image_count = len(gallery_items)
    except Exception:
        pass
    
    # Method 3: Look for image count in metadata or specific elements
    try:
        # Look for text containing image count
        text_content = page.content()
        # Match patterns like "24 images", "15 photos", etc.
        patterns = [
            r'(\d+)\s*(?:images?|photos?|pictures?)',
            r'image[s]?\s*:\s*(\d+)',
            r'(\d+)\s*items?'
        ]
        for pattern in patterns:
            matches = re.findall(pattern, text_content, re.IGNORECASE)
            if matches:
                counts = [int(m) for m in matches]
                potential_count = max(counts)
                if potential_count > image_count and potential_count < 10000:
                    image_count = potential_count
                    break
    except Exception:
        pass
    
    return image_count

def browse_gallery(url: str, browser: Browser) -> Dict[str, Any]:
    """Browse a gallery URL and extract image count"""
    context = browser.new_context(
        viewport={'width': 1920, 'height': 1080},
        user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    )
    page = context.new_page()
    stealth_sync(page)
    
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=30000)
        # Wait for page to settle
        page.wait_for_timeout(3000)
        
        # Try to handle lazy loading
        try:
            page.evaluate("""() => {
                const lazyImages = document.querySelectorAll('img[data-src]');
                lazyImages.forEach(img => {
                    img.src = img.dataset.src;
                });
            }""")
        except Exception:
            pass
        
        image_count = extract_image_count(page)
        
        return {
            'url': url,
            'image_count': image_count,
            'status': 'success',
            'message': f'Found {image_count} images'
        }
    except Exception as e:
        return {
            'url': url,
            'image_count': 0,
            'status': 'error',
            'message': f'Failed to browse: {str(e)}'
        }
    finally:
        context.close()

def rank_galleries(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rank galleries based on image count"""
    # Filter successful results
    successful = [r for r in results if r['status'] == 'success']
    failed = [r for r in results if r['status'] == 'error']
    
    # Sort by image count descending
    successful.sort(key=lambda x: x['image_count'], reverse=True)
    
    # Assign ranks
    ranked = []
    for idx, result in enumerate(successful):
        ranked.append({
            'url': result['url'],
            'rank': idx + 1,
            'score': result['image_count'],
            'status': 'success',
            'message': result['message']
        })
    
    # Add failed entries with ranks
    for result in failed:
        ranked.append({
            'url': result['url'],
            'rank': len(successful) + 1,
            'score': 0,
            'status': 'error',
            'message': result['message']
        })
    
    return ranked

def update_core_memory(url: str, data: Dict[str, Any]) -> None:
    """Store gallery data in core memory"""
    global core_memory
    core_memory[url] = data

def get_from_core_memory(url: str) -> Dict[str, Any]:
    """Retrieve gallery data from core memory"""
    return core_memory.get(url, {})

def run_skill(image_count: int, url: str) -> Dict[str, Any]:
    """Skill function to process extracted image count"""
    return {
        'url': url,
        'image_count': image_count,
        'processed': True
    }

def create_skill(gallery_urls: List[str]) -> List[Dict[str, Any]]:
    """Create ranking skill based on stored data"""
    results = []
    for url in gallery_urls:
        data = get_from_core_memory(url)
        if data:
            results.append(data)
        else:
            results.append({
                'url': url,
                'image_count': 0,
                'status': 'error',
                'message': 'No data found in core memory'
            })
    return rank_galleries(results)

def web_search(query: str) -> List[Dict[str, Any]]:
    """Perform web search (stub implementation)"""
    # This would integrate with actual search API
    return []

def run(input_data: dict) -> dict:
    """
    Main entry point for the rank_galleries tool.
    
    Args:
        input_data: Dictionary containing 'gallery_urls' list
        
    Returns:
        Dictionary with 'success' boolean and 'result' string
    """
    global core_memory
    core_memory = {}  # Reset core memory
    
    gallery_urls = input_data.get('gallery_urls', [])
    
    if not gallery_urls:
        return {
            'success': False,
            'result': json.dumps({'error': 'No gallery URLs provided'})
        }
    
    results = []
    
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        
        for url in gallery_urls:
            # Validate URL
            if not validate_url(url):
                result = {
                    'url': url,
                    'image_count': 0,
                    'status': 'error',
                    'message': 'Invalid URL format'
                }
                results.append(result)
                update_core_memory(url, result)
                continue
            
            # Browse gallery
            result = browse_gallery(url, browser)
            results.append(result)
            
            # Update core memory with extracted data
            update_core_memory(url, result)
            
            # Run skill to process the data
            processed = run_skill(result['image_count'], url)
            
        browser.close()
    
    # Create skill to rank galleries
    ranked_results = create_skill(gallery_urls)
    
    return {
        'success': True,
        'result': json.dumps(ranked_results)
    }

if __name__ == '__main__':
    # Example usage
    test_input = {
        'gallery_urls': [
            'https://example.com/gallery1',
            'https://example.com/gallery2'
        ]
    }
    print(json.dumps(run(test_input), indent=2))