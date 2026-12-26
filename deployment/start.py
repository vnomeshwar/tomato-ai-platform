"""Use the hosting provider's assigned HTTP port."""
import os
import uvicorn

if __name__=="__main__":
    uvicorn.run("deployment.main:app",host="0.0.0.0",port=int(os.getenv("PORT","8000")),workers=1)
