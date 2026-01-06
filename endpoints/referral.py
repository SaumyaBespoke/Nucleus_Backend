from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from typing import Optional
from database import get_db

router = APIRouter()

# @router.get("/referral", response_model=EventListResponse)
# def get_referral():
#     return {"message": "referred"}