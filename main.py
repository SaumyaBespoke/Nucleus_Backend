from fastapi import FastAPI
from database import init_db
from endpoints import user, job_posting
from endpoints import referral


app = FastAPI()

@app.get("/")
def read_root():
    return {"message": "FastAPI is working!"}



@app.on_event("startup")
async def startup_event():
    """Initialize database on startup"""
    init_db()



# app.include_router(referral.router, prefix="/api/1.0", tags=["referral"])
app.include_router(job_posting.router, prefix="/api/1.0", tags=["jobPosting"])
app.include_router(user.router, prefix="/api/1.0", tags=["users"])
