import random
import string
from typing import Any, Dict
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security.oauth2 import OAuth2PasswordRequestForm
from openjiuwen.core.common.logging import logger

from openjiuwen_studio.core.config import settings
from openjiuwen_studio.core.database import milliseconds
from openjiuwen_studio.core.manager.login_manager.session_auth import *
from openjiuwen_studio.core.manager.login_manager.session_auth import (create_access_token,
                                                         create_refresh_token,
                                                         refresh_access_token,
                                                         verify_password,
                                                         verify_refresh_token)
from openjiuwen_studio.core.manager.repositories.user_repository import user_repository
from openjiuwen_studio.core.manager.model_manager.utils import SecurityUtils
from openjiuwen_studio.core.manager.login_manager.user import get_user_email
from openjiuwen_studio.core.manager.login_manager.security_manager import SecurityManager
from openjiuwen_studio.routers.users import create_user_response, get_current_user

from openjiuwen_studio.schemas.common import ResponseModel
from openjiuwen_studio.schemas.user import RefreshTokenRequest, UserDBPd

auth_router = APIRouter()
security_utils = SecurityUtils()


@auth_router.post("/login")
async def login(request: Request, form_data: OAuth2PasswordRequestForm = Depends()):
    """
    登录接口：校验用户名与密码，密码错误或用户不存在时返回 401
    不再提供免密登录与免密自动注册（agent-studio:F-002 修复）
    """
    try:
        SecurityManager.login_rate_limit(request.client.host)
        username = form_data.username
        password = form_data.password
        logger.info(f"username: {username}")

        # 检查用户是否存在并获取用户数据
        ret = user_repository.get_user_tbl(email=username)

        # 用户不存在或数据为空：直接返回 401，禁止免密自动注册
        if ret["code"] != status.HTTP_200_OK or not ret.get("data"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        user_data = ret.get("data")
        user_db = UserDBPd(**user_data)

        # 检查账号是否因连续失败被锁定
        lock_info = SecurityManager.get_lock_info(username)
        if lock_info["is_locked"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User is locked due to too many failed login attempts. Please try again later.",
            )

        # 强制密码校验（verify_password 内部使用恒定时间比较）
        if not verify_password(password, user_db):
            SecurityManager.record_login_failure(username)
            remain = max(
                0,
                SecurityManager.MAX_LOGIN_ATTEMPTS - (lock_info["current_fail_count"] + 1),
            )
            raise HTTPException(status_code=401, detail=f"密码错误，还剩 {remain} 次尝试机会")

        # 密码正确，清除失败计数
        SecurityManager.clear_auth_status(username)

        # Create access token
        access_token_expires = timedelta(minutes=settings.access_token_expire_minutes)
        access_token = create_access_token(
            data={"sub": user_db.email},
            expires_delta=access_token_expires
        )

        # Create refresh token
        refresh_token_ = create_refresh_token(data={"sub": user_db.email})

        # Update session key in database
        encrypted_access_token = security_utils.encrypt_api_key(access_token)
        user_repository.update_session_key(user_db.email, encrypted_access_token)

        user_response = create_user_response(user_db, False)
        return {
            "access_token": access_token,
            "refresh_token": refresh_token_,
            "token_type": "bearer",
            "user": user_response.dict()
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Login process failed: {str(e)}")
        raise HTTPException(status_code=500, detail="Login process failed")


@auth_router.get("/verify_access_token", response_model=ResponseModel[dict])
async def verify_access_token(token: str = Depends(oauth2_scheme)):
    from openjiuwen_studio.core.manager.login_manager.auth_service import AuthService
    result = await AuthService.verify_access_token(token)
    return ResponseModel(
        code=200,
        message="token 校验成功",
        data=result
    )


@auth_router.post("/logout", response_model=ResponseModel[dict])
async def logout(current_user: Dict[str, Any] = Depends(get_current_user)):
    """User logout endpoint"""
    # 清空用户的session_key
    user_repository.update_session_key(get_user_email(current_user), '')
    # In a real application, you might want to blacklist the token
    return ResponseModel(
        code=status.HTTP_200_OK,
        message="Logged out successfully",
        data={}
    )


@auth_router.post("/refresh", response_model=ResponseModel[dict])
async def refresh_token(request: RefreshTokenRequest):
    """Refresh access token endpoint"""
    try:
        new_access_token = refresh_access_token(request.refreshToken)

        if not new_access_token:
            raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

        # Update session key in database with new access token
        # Extract email from refresh token payload
        payload = verify_refresh_token(request.refreshToken)
        if payload and payload.get("sub"):
            encrypted_new_access_token = security_utils.encrypt_api_key(new_access_token)
            user_repository.update_session_key(payload["sub"], encrypted_new_access_token)

        return ResponseModel(
            code=status.HTTP_200_OK,
            message="Token refreshed successfully",
            data={
                "token": new_access_token,
                "token_type": "bearer"
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to refresh token") from e
