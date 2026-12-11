import hashlib
import hmac
import json
import requests
import os

def test_whatsapp_webhook():
    # ── Configuration ──────────────────────────────────────────────────────────
    # Match these to your temporary local test environment if needed
    url = "http://localhost:8000/whatsapp"
    app_secret = "test_secret"
    
    # ── Mock Payload ───────────────────────────────────────────────────────────
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WHATSAPP_BUSINESS_ACCOUNT_ID",
                "changes": [
                    {
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550000000",
                                "phone_number_id": "123456789"
                            },
                            "contacts": [{"profile": {"name": "Test User"}, "wa_id": "15551234567"}],
                            "messages": [
                                {
                                    "from": "15551234567",
                                    "id": "wamid.HBgLMTU1NTEyMzQ1NjcVAgARGBI5OUNFNDU4M0I5OEYyOUEyAA==",
                                    "timestamp": "1711850000",
                                    "text": {"body": "Hello agent! This is a test from WhatsApp."},
                                    "type": "text"
                                }
                            ]
                        },
                        "field": "messages"
                    }
                ]
            }
        ]
    }
    
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    
    headers = {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": signature
    }
    
    print(f"Sending mock WhatsApp message to {url}...")
    try:
        response = requests.post(url, data=body, headers=headers)
        print(f"Status: {response.status_code}")
        print(f"Response: {response.text}")
        
        if response.status_code == 200:
            print("\n✅ Webhook accepted the message!")
        elif response.status_code == 503:
            print("\n⚠️ Webhook rejected the message (503). This is expected if keys are not configured in .env.")
        else:
            print(f"\n❌ Webhook failed with status {response.status_code}")
            
    except requests.exceptions.ConnectionError:
        print("\n❌ FAILED: Could not connect to the server. Make sure main.py is running on port 8000.")

if __name__ == "__main__":
    test_whatsapp_webhook()
