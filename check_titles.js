fetch('https://cinelog-backend-w7ku.onrender.com/api/reviews')
  .then(res => res.json())
  .then(data => {
    data.reviews.forEach(r => console.log(r.movie.title));
  });
