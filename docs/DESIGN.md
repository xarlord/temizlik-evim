# System Architecture & Design

This document outlines the high-level architecture and design of the **Temizlik Evim** application.

## Overview

Temizlik Evim uses a typical client-server architecture consisting of:

1. **Frontend (Client)**: A web-based application (e.g., React/Next.js) for end-users (customers) and cleaners.
2. **Backend API (Server)**: A Node.js/Express.js application providing RESTful APIs.
3. **Database**: A PostgreSQL relational database to store users, bookings, payments, and reviews.
4. **Third-Party Integrations**: Payment gateways (e.g., Stripe/Iyzico), SMS/Email notification services.

## Core Data Models

### User
- `id` (UUID)
- `email` (String)
- `password_hash` (String)
- `role` (Enum: CUSTOMER, CLEANER, ADMIN)
- `first_name` (String)
- `last_name` (String)
- `phone` (String)
- `created_at` (Timestamp)

### Booking
- `id` (UUID)
- `customer_id` (UUID, FK to User)
- `cleaner_id` (UUID, FK to User, nullable initially)
- `service_type` (String, e.g., 'Standard', 'Deep Cleaning')
- `status` (Enum: PENDING, CONFIRMED, IN_PROGRESS, COMPLETED, CANCELLED)
- `scheduled_time` (Timestamp)
- `price` (Decimal)
- `address` (String)

### Payment
- `id` (UUID)
- `booking_id` (UUID, FK to Booking)
- `amount` (Decimal)
- `status` (Enum: PENDING, SUCCESS, FAILED, REFUNDED)
- `transaction_id` (String)
- `created_at` (Timestamp)

### Review
- `id` (UUID)
- `booking_id` (UUID, FK to Booking)
- `reviewer_id` (UUID, FK to User)
- `reviewee_id` (UUID, FK to User)
- `rating` (Integer, 1-5)
- `comment` (Text)

## Key API Endpoints

### Authentication
- `POST /api/auth/register` - Register a new user.
- `POST /api/auth/login` - Authenticate and receive a token (JWT).
- `POST /api/auth/logout` - Invalidate the current session.

### Users
- `GET /api/users/me` - Get current user profile.
- `PUT /api/users/me` - Update user profile.

### Bookings
- `POST /api/bookings` - Create a new booking request.
- `GET /api/bookings` - List bookings (filters vary by role).
- `GET /api/bookings/:id` - Get details of a specific booking.
- `PUT /api/bookings/:id/status` - Update booking status (e.g., Cleaner accepts, Customer cancels).

### Reviews
- `POST /api/bookings/:id/reviews` - Submit a review for a completed booking.
- `GET /api/users/:id/reviews` - Get reviews for a specific user (cleaner/customer).

## Future Considerations

- Implement real-time chat between customers and cleaners.
- Introduce an AI-based recommendation system to match customers with the best cleaners.
- Expand platform to support mobile apps (React Native/Flutter).
