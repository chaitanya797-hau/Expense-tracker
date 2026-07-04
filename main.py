import calendar
from datetime import datetime, date
from typing import Optional

from fastapi import FastAPI, Depends, Request, Form, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field

import database
import models
import auth

# Initialize Database tables
models.Base.metadata.create_all(bind=database.engine)

app = FastAPI(title="RupeeFlow - Expense Tracker")

# Mount templates directory
templates = Jinja2Templates(directory="templates")

# Register global template variable logic
@app.middleware("http")
async def add_current_user_to_templates(request: Request, call_next):
    # Retrieve user silently if token exists
    request.state.user = None
    token = request.cookies.get(auth.COOKIE_NAME)
    if token:
        if token.startswith("Bearer "):
            token = token[7:]
        try:
            payload = auth.jwt.decode(token, auth.SECRET_KEY, algorithms=[auth.ALGORITHM])
            username = payload.get("sub")
            if username:
                db = next(database.get_db())
                user = db.query(models.User).filter(models.User.username == username).first()
                if user:
                    request.state.user = user
        except Exception:
            pass
    
    response = await call_next(request)
    return response

# Custom HTML template response renderer that automatically adds current_user
def render_template(template_name: str, request: Request, context: dict = {}):
    context["request"] = request
    context["current_user"] = request.state.user
    return templates.TemplateResponse(request=request, name=template_name, context=context)

# Register custom exception handler for Auth failures
@app.exception_handler(auth.AuthException)
async def auth_exception_handler(request: Request, exc: auth.AuthException):
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": exc.detail}
        )
    # Redirect web pages to login page with a parameter
    return RedirectResponse(url="/login?error=Session expired or unauthorized. Please log in.")

# API request validation schemas
class IncomeUpdateSchema(BaseModel):
    amount: float = Field(..., ge=0)
    month: int = Field(..., ge=1, le=12)
    year: int = Field(..., ge=2000, le=2100)

class ExpenseCreateSchema(BaseModel):
    amount: float = Field(..., gt=0)
    date: date
    category: str
    description: Optional[str] = None


# ==============================================
# WEB PAGE ROUTES (HTML rendering)
# ==============================================

@app.get("/")
def read_root(request: Request):
    if request.state.user:
        return RedirectResponse(url="/dashboard")
    return RedirectResponse(url="/login")

@app.get("/login", response_class=HTMLResponse)
def login_get(request: Request, error: Optional[str] = None):
    if request.state.user:
        return RedirectResponse(url="/dashboard")
    return render_template("login.html", request, {"error": error})

@app.post("/login")
def login_post(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(database.get_db)
):
    user = db.query(models.User).filter(models.User.username == username).first()
    if not user or not auth.verify_password(password, user.hashed_password):
        return render_template("login.html", request, {"error": "Invalid username or password"})
    
    # Create token and set it in HttpOnly cookie
    access_token = auth.create_access_token(data={"sub": user.username})
    response = RedirectResponse(url="/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        key=auth.COOKIE_NAME,
        value=f"Bearer {access_token}",
        httponly=True,
        max_age=auth.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        samesite="lax",
        secure=False  # Set to True in production
    )
    return response

@app.get("/signup", response_class=HTMLResponse)
def signup_get(request: Request, error: Optional[str] = None):
    if request.state.user:
        return RedirectResponse(url="/dashboard")
    return render_template("signup.html", request, {"error": error})

@app.post("/signup")
def signup_post(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(database.get_db)
):
    if password != confirm_password:
        return render_template("signup.html", request, {"error": "Passwords do not match"})
    
    # Check if username exists
    existing_user = db.query(models.User).filter(models.User.username == username).first()
    if existing_user:
        return render_template("signup.html", request, {"error": "Username already taken"})
    
    # Create user
    hashed_pwd = auth.get_password_hash(password)
    new_user = models.User(username=username, hashed_password=hashed_pwd)
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    
    # Auto log in user after sign up
    access_token = auth.create_access_token(data={"sub": new_user.username})
    response = RedirectResponse(url="/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        key=auth.COOKIE_NAME,
        value=f"Bearer {access_token}",
        httponly=True,
        max_age=auth.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        samesite="lax",
        secure=False
    )
    return response

@app.get("/logout")
def logout():
    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(auth.COOKIE_NAME)
    return response

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_get(request: Request, current_user: models.User = Depends(auth.get_current_user)):
    return render_template("dashboard.html", request)


# ==============================================
# REST API ENDPOINTS
# ==============================================

@app.post("/api/income")
def update_income(
    payload: IncomeUpdateSchema,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db)
):
    # Check if income entry already exists for this user, month, year
    income = db.query(models.Income).filter(
        models.Income.user_id == current_user.id,
        models.Income.year == payload.year,
        models.Income.month == payload.month
    ).first()
    
    if income:
        income.amount = payload.amount
    else:
        income = models.Income(
            user_id=current_user.id,
            year=payload.year,
            month=payload.month,
            amount=payload.amount
        )
        db.add(income)
        
    db.commit()
    return {"message": "Income set successfully", "amount": payload.amount}

@app.post("/api/expenses")
def create_expense(
    payload: ExpenseCreateSchema,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db)
):
    expense = models.Expense(
        user_id=current_user.id,
        amount=payload.amount,
        date=payload.date,
        category=payload.category,
        description=payload.description
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return expense

@app.put("/api/expenses/{expense_id}")
def update_expense(
    expense_id: int,
    payload: ExpenseCreateSchema,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db)
):
    expense = db.query(models.Expense).filter(
        models.Expense.id == expense_id,
        models.Expense.user_id == current_user.id
    ).first()
    
    if not expense:
        raise HTTPException(status_code=404, detail="Expense log not found")
        
    expense.amount = payload.amount
    expense.date = payload.date
    expense.category = payload.category
    expense.description = payload.description
    
    db.commit()
    db.refresh(expense)
    return expense

@app.delete("/api/expenses/{expense_id}")
def delete_expense(
    expense_id: int,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db)
):
    expense = db.query(models.Expense).filter(
        models.Expense.id == expense_id,
        models.Expense.user_id == current_user.id
    ).first()
    
    if not expense:
        raise HTTPException(status_code=404, detail="Expense log not found")
        
    db.delete(expense)
    db.commit()
    return {"message": "Expense log deleted successfully"}

@app.get("/api/dashboard/data")
def get_dashboard_data(
    month: int,
    year: int,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db)
):
    # Fetch user's monthly income
    income_record = db.query(models.Income).filter(
        models.Income.user_id == current_user.id,
        models.Income.year == year,
        models.Income.month == month
    ).first()
    
    monthly_income = income_record.amount if income_record else 0.0

    # Fetch expenses for the filtered month & year
    # In SQLite, dates can be filtered by comparing components or querying dates between start and end of month
    start_date = date(year, month, 1)
    _, last_day = calendar.monthrange(year, month)
    end_date = date(year, month, last_day)

    expenses = db.query(models.Expense).filter(
        models.Expense.user_id == current_user.id,
        models.Expense.date >= start_date,
        models.Expense.date <= end_date
    ).all()

    # Process Daily Trend Chart Data
    # List of days from 1 to last_day
    daily_totals = {day: 0.0 for day in range(1, last_day + 1)}
    for exp in expenses:
        daily_totals[exp.date.day] += exp.amount
        
    daily_labels = [str(d) for d in range(1, last_day + 1)]
    daily_values = [daily_totals[d] for d in range(1, last_day + 1)]

    # Process Category Breakdown Doughnut Chart Data
    category_totals = {}
    for exp in expenses:
        category_totals[exp.category] = category_totals.get(exp.category, 0.0) + exp.amount

    # Standard categories to align ordering if needed, or dynamic
    category_labels = list(category_totals.keys())
    category_values = list(category_totals.values())

    # Format expenses objects list for json output
    expenses_list = [{
        "id": exp.id,
        "amount": exp.amount,
        "date": exp.date.strftime("%Y-%m-%d"),
        "category": exp.category,
        "description": exp.description
    } for exp in expenses]

    return {
        "monthly_income": monthly_income,
        "expenses": expenses_list,
        "chart_data": {
            "daily_trend": {
                "labels": daily_labels,
                "values": daily_values
            },
            "category_breakdown": {
                "labels": category_labels,
                "values": category_values
            }
        }
    }
